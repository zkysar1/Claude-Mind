"""POST /v1/aspirations/claim — independent-read claim gate ().

A goal tagged ``independent-read`` is an independent, NON-AUTHOR read. This test
pins the claim-time refusal the gate adds:

  * an ALPHA claim on an independent-read goal is REFUSED (400
    ``independent_read_refused``), and NOTHING is written to the store — a
    refused claim must leave the goal pending and unclaimed;
  * a NON-ALPHA claim on the SAME goal SUCCEEDS (200) — the read stays
    independent, and the gate must not wedge legitimate claimants;
  * an ALPHA claim on an UNTAGGED goal is unaffected (200) — the gate reads the
    tag, not the title wording, and must not refuse goals that merely LOOK like
    independent reads in prose.

The refusal is keyed on the marker (tag ``independent-read``) and the identity
the rule names (``alpha``). It is deliberately NOT the generic ``intended_agent``
refusal: an independent-read goal left with ``intended_agent`` unset or
``either`` passes ``_routes_away_from`` for every agent, which is exactly the
gap this gate closes. The seed below therefore leaves ``intended_agent`` unset.

Hermetic: a tmp world served by the in-process daemon thread,
STORAGE_BACKEND=local (mind_api/tests/conftest.py pins it). Claim POSTs carry a
sid (the endpoint refuses sid-less world-goal claims).
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# Claim POSTs MUST carry a sid: the endpoint refuses sid-less world-goal claims.
SID = "77777777-bbbb-cccc-dddd-777777777777"

GID = "g-778-18062"   # the independent-read goal under test
ASP = "asp-778"

SEEDED_LAST_MODIFIED = "2026-01-01T00:00:00"


def _post(port, path, query, *, agent="alpha", body=None):
    url = f"http://127.0.0.1:{port}{path}?{urllib.parse.urlencode(query)}"
    data = None if body is None else body.encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    if agent:
        req.add_header("X-Mind-Agent", agent)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def _claim(port, gid, *, agent="alpha", sid=SID):
    return _post(port, "/v1/aspirations/claim",
                 {"id": gid, "agent": agent, "sid": sid})


def _goal(gid, **extra):
    goal = {"id": gid, "title": f"Goal {gid}", "status": "pending",
            "recurring": False, "priority": "MEDIUM",
            "last_modified": SEEDED_LAST_MODIFIED}
    goal.update(extra)
    return goal


def _asp(aid, goal):
    return {"id": aid, "title": f"Aspiration {aid}", "status": "active",
            "priority": "LOW", "archived": False, "selection_count": 0,
            "last_selected": "2026-01-01T00:00:00", "goals": [goal],
            "progress": {"completed_goals": 0, "total_goals": 1, "recurring_goals": 0}}


def _seed(world: Path, goal):
    world.mkdir(parents=True, exist_ok=True)
    rows = [_asp(ASP, goal)]
    (world / "aspirations.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=True) + "\n" for r in rows), encoding="utf-8")


def _read(world: Path, gid: str):
    for line in (world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        for goal in json.loads(line).get("goals", []):
            if goal.get("id") == gid:
                return goal
    raise AssertionError(f"goal {gid} not found in {world}")


# ---------------------------------------------------------------------------
# The refusal: alpha on an independent-read goal
# ---------------------------------------------------------------------------

def test_alpha_claim_on_independent_read_goal_is_refused(running_daemon):
    project_root, port = running_daemon
    world = project_root / "world"
    # intended_agent DELIBERATELY unset: the existing _routes_away_from check
    # returns False for unset/either, so this shape passes that gate today and
    # is exactly what the new marker gate must catch.
    _seed(world, _goal(GID, tags=["independent-read"]))

    status, body = _claim(port, GID, agent="alpha")

    assert status == 400, f"alpha claim on an independent-read goal must be refused, got {status}: {body}"
    assert body.get("error") == "independent_read_refused", body
    # The refusal NAMES the rule / marker.
    assert "independent-read" in json.dumps(body), body


def test_refused_claim_writes_nothing(running_daemon):
    """A refused claim must leave the goal pending and unclaimed (no stray
    in-progress write — guard-2793/923/5550)."""
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, _goal(GID, tags=["independent-read"]))

    status, body = _claim(port, GID, agent="alpha")
    assert status == 400

    goal = _read(world, GID)
    assert goal["status"] == "pending", "a refused claim must not flip status"
    assert not goal.get("claimed_by"), "a refused claim must not stamp claimed_by"
    assert not goal.get("claimed_by_sid"), "a refused claim must not stamp claimed_by_sid"


# ---------------------------------------------------------------------------
# The pass: a non-alpha claim on the SAME goal succeeds
# ---------------------------------------------------------------------------

def test_non_alpha_claim_on_independent_read_goal_succeeds(running_daemon):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, _goal(GID, tags=["independent-read"]))

    status, body = _claim(port, GID, agent="bravo")

    assert status == 200, f"non-alpha claim must pass, got {status}: {body}"
    goal = _read(world, GID)
    assert goal["claimed_by"] == "bravo"


# ---------------------------------------------------------------------------
# The gate reads the TAG, not the title: an untagged look-alike is unaffected
# ---------------------------------------------------------------------------

def test_alpha_claim_on_untagged_lookalike_goal_passes(running_daemon):
    """A goal whose TITLE says 'independent non-alpha read' but which carries NO
    'independent-read' tag must NOT be refused — the rule reads the marker, and
    title wording is only a subset of the tagged set."""
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, _goal(GID,
                       title="Review: independent non-alpha read of PR 1320",
                       tags=["framework-fix"]))

    status, body = _claim(port, GID, agent="alpha")

    assert status == 200, f"untagged look-alike must pass, got {status}: {body}"
    goal = _read(world, GID)
    assert goal["claimed_by"] == "alpha"
