"""test_add_goal_lane_veto_stamp.py — wiring test for .

Phase D of the add-goal endpoint stamps `intended_agent` from the capability
router. The router's Tier-2 category route hands a goal to the owner of its
vertical category. That used to ignore the owner's standing lane rule (the
registry the claim gate reads), so a code goal in a vertical category was
stamped to an owner whose lane rule forbids code, and the owner refused it at
claim time. Phase D now passes the router a `lane_veto` built on
`lane_pin.evaluate` over the daemon's own world.

Pinned here, end to end through the real add-goal endpoint:
  1. A code goal in the vertical category is NOT stamped to the owner, and the
     same goal IS stamped to the owner once the registry no longer pins them
     (so the registry, not something else, is what changed the stamp).
  2. A live-session goal in the same category still routes to the owner.
  3. A veto that raises fails OPEN: the goal files and the category route
     applies, loudly (a WARN on stderr), never a 500 (guard-3001).

Pattern: in-process DaemonFixture + direct HTTP POST, as in
test_add_goal_handoff_intended_agent.py. The roster is pinned the same way
(`_agents._from_team_state`), and the router tables are patched on the module
object the daemon imported (`gates.capability_route`), since they are snapshots
taken at import and the tmp world's overlay cannot reach them.
"""

from __future__ import annotations

import contextlib
import json
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

import _agents  # noqa: E402
from _daemon_fixture import DaemonFixture  # noqa: E402
from gates import capability_route as cr_pkg  # noqa: E402
from mind_api.src.endpoints import aspirations_write as aw  # noqa: E402

# A real vocabulary name: the endpoint's final validation refuses an
# intended_agent outside the live vocabulary (400 validation_failed).
OWNER = "echo"
CATEGORY = "vertical-lane"
_ROSTER = ("alpha", "zeta", OWNER)

_IN_CELL = (
    "RUN WIDGET SESSIONS: agent-initiated headless sessions on staging "
    "(standing item, recurring 1h); in-session verification (clean boot, "
    "autonomous steps); trace capture to storage; RELAY/BOX-LOCAL fixes only "
    "(relay, portproxy, host plugin, host config, box infra); host-only "
    "provisioning; own agent hygiene (temp drain, own experience-store "
    "maintenance)."
)
_OUT_CELL = (
    "ALL CODE work: gadget scripts, client scripts, workflows, analyzers, "
    "env-server, framework scripts, trace log analysis/measurement, web-API "
    "probes runnable from any box, doc trims. Echo FILES code defects "
    "with evidence (error text, session id, storage path) and never "
    "root-causes or fixes them inline. Selector score is NOT a justification "
    "for an out-of-lane claim."
)
_PINNED_REGISTRY = (
    "# Capability Routing\n\nPreamble prose.\n\n"
    "## Standing Lane Pins\n\n"
    "| id | agent | in-lane | out-of-lane | pinned | provenance | expires |\n"
    "|----|-------|---------|-------------|--------|------------|---------|\n"
    f"| pin-t01 | {OWNER} | {_IN_CELL} | {_OUT_CELL} | 2026-08-06 | "
    "user directive | user directive only (revoke by deleting this row) |\n"
    "\n## Some Later Section\n\nUnrelated content.\n"
)
_UNPINNED_REGISTRY = (
    "# Capability Routing\n\nPreamble prose.\n\n"
    "## Standing Lane Pins\n\n"
    "| id | agent | in-lane | out-of-lane | pinned | provenance | expires |\n"
    "|----|-------|---------|-------------|--------|------------|---------|\n"
    "\n## Some Later Section\n\nUnrelated content.\n"
)

CODE_TITLE = "Fix: retry logic in the client scripts"
LIVE_TITLE = "Run widget sessions on staging"


@contextlib.contextmanager
def _fixture_daemon(world: Path):
    """DaemonFixture with the roster and the router tables pinned.

    The roster is read from the CHECKOUT's team-state, never the tmp world
    (g-374-628-c), so it is replaced at its one reader. The tables are
    import-time snapshots of the live overlay, so they are replaced on the
    module the daemon actually uses. The real chain still runs from there:
    Phase D -> evaluate -> _classify -> lane_veto -> lane_pin.evaluate.
    """
    with mock.patch.object(_agents, "_from_team_state", lambda root: _ROSTER), \
            mock.patch.object(_agents, "_CACHE", None), \
            mock.patch.object(cr_pkg, "TITLE_PREFIX_ROUTES", {}), \
            mock.patch.object(cr_pkg, "CATEGORY_ROUTES", {
                CATEGORY: (OWNER, 0.80, "vertical category -> owner")}), \
            mock.patch.object(cr_pkg, "DESCRIPTION_HEURISTICS", []), \
            DaemonFixture(world) as df:
        yield df


def _make_world(tmp: Path, registry: str) -> Path:
    """Tempdir world with asp-100 and the capability-routing registry."""
    world = tmp / "world"
    world.mkdir()

    asp = {
        "id": "asp-100",
        "title": "lane veto stamp regression",
        "motivation": "Test Phase D lane-rule veto on the category route",
        "scope": "project",
        "priority": "MEDIUM",
        "status": "active",
        "created": "2026-07-01T00:00:00",
        "goals": [],
    }
    with open(world / "aspirations.jsonl", "w", encoding="utf-8") as f:
        f.write(json.dumps(asp, ensure_ascii=False) + "\n")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")

    (world / "team-state.yaml").write_text(
        "agent_status:\n"
        "  alpha:\n    last_active: '2026-07-01T00:00:00'\n"
        f"  {OWNER}:\n    last_active: '2026-07-01T00:00:00'\n",
        encoding="utf-8",
    )
    (world / "conventions").mkdir()
    (world / "conventions" / "capability-routing.md").write_text(
        registry, encoding="utf-8")

    agent_dir = tmp / "alpha"
    agent_dir.mkdir()
    (agent_dir / "session").mkdir()
    (agent_dir / "aspirations.jsonl").write_text("", encoding="utf-8")
    (agent_dir / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return world


def _add_goal(port: int, body: dict, agent: str = "alpha") -> tuple[int, str]:
    url = (f"http://127.0.0.1:{port}/v1/aspirations/add-goal"
           "?asp_id=asp-100&source=world")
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


def _find_goal_by_title(world: Path, title: str) -> dict | None:
    text = (world / "aspirations.jsonl").read_text(encoding="utf-8")
    for line in text.splitlines():
        if not line.strip():
            continue
        asp = json.loads(line)
        for g in asp.get("goals", []):
            if g.get("title") == title:
                return g
    return None


def _body(title: str) -> dict:
    return {
        "title": title,
        "description": "Phase D lane-veto routing regression",
        "category": CATEGORY,
        "priority": "MEDIUM",
        "status": "pending",
        "blocked_by": [],
        "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
        "origin_signal": "user_directive",
        "participants": ["agent"],
    }


def _file_and_read(df, world: Path, title: str) -> dict:
    status, out = _add_goal(df.port, _body(title))
    assert status == 200, f"add-goal status={status}; body={out!r}"
    g = _find_goal_by_title(world, title)
    assert g is not None, f"goal not found on disk; resp={out!r}"
    return g


def test_code_goal_is_not_stamped_to_an_owner_whose_lane_forbids_code():
    """With the owner pinned, a code goal in their vertical category is not
    stamped to them and a live-session goal in the same category still is."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _PINNED_REGISTRY)
        with _fixture_daemon(world) as df:
            code = _file_and_read(df, world, CODE_TITLE)
            assert code.get("intended_agent") != OWNER, (
                "a code goal must not be stamped to an owner whose standing "
                f"lane rule forbids code; got {code.get('intended_agent')!r} "
                f"for {code.get('id')!r} (g-115-13281)")
            live = _file_and_read(df, world, LIVE_TITLE)
            assert live.get("intended_agent") == OWNER, (
                "a live-session goal in the vertical category must still route "
                f"to the owner; got {live.get('intended_agent')!r}")


def test_same_code_goal_is_stamped_to_the_owner_once_the_pin_is_gone():
    """Control: the identical filing with the pin row deleted routes to the
    owner, so the registry is what changed the stamp above."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _UNPINNED_REGISTRY)
        with _fixture_daemon(world) as df:
            code = _file_and_read(df, world, CODE_TITLE)
            assert code.get("intended_agent") == OWNER, (
                "with no pin the category route must apply unchanged; got "
                f"{code.get('intended_agent')!r}")


def test_a_raising_veto_fails_open_loudly(capfd):
    """If the lane gate raises, the filing still succeeds and the category
    route applies; the failure is reported on stderr, never a 500."""
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd), _PINNED_REGISTRY)
        with _fixture_daemon(world) as df, \
                mock.patch.object(aw, "_lane_pin_eval",
                                  side_effect=RuntimeError("registry exploded")):
            code = _file_and_read(df, world, CODE_TITLE)
            assert code.get("intended_agent") == OWNER, (
                "a failed veto must fail open to the category route; got "
                f"{code.get('intended_agent')!r}")
    err = capfd.readouterr().err
    assert "lane-rule veto raised" in err and "registry exploded" in err, err[-600:]


if __name__ == "__main__":
    test_code_goal_is_not_stamped_to_an_owner_whose_lane_forbids_code()
    test_same_code_goal_is_stamped_to_the_owner_once_the_pin_is_gone()
    print("ok")
