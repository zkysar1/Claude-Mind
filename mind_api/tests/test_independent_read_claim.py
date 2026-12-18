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

import pytest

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
    # : the title names alpha as excluded ("non-alpha"), so the claim
    # carries the gate's text flag as a warning -- and still succeeds.
    warnings = body.get("warnings") or []
    assert len(warnings) == 1 and "'alpha'" in warnings[0], body


# ---------------------------------------------------------------------------
# : not_by, the suffix tag, the text flag, and the write paths
# ---------------------------------------------------------------------------

from mind_api.src.endpoints import aspirations_write as aw  # noqa: E402


def _add_goal(port, goal, asp_id=ASP):
    return _post(port, "/v1/aspirations/add-goal",
                 {"asp_id": asp_id, "source": "world"}, body=json.dumps(goal))


def _filing(title, **extra):
    g = {"title": title, "priority": "MEDIUM", "participants": ["agent"],
         "origin_signal": f"idea:{GID}"}
    g.update(extra)
    return g


def test_not_by_claim_is_refused_and_writes_nothing(running_daemon):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, _goal(GID, title="Review: PR 900", not_by=["bravo"]))

    status, body = _claim(port, GID, agent="bravo")
    assert status == 400, body
    assert body.get("error") == "independent_read_refused", body
    assert "not_by" in json.dumps(body), body
    goal = _read(world, GID)
    assert goal["status"] == "pending" and not goal.get("claimed_by"), goal

    status, body = _claim(port, GID, agent="alpha")
    assert status == 200, body
    assert "warnings" not in body, body
    assert _read(world, GID)["claimed_by"] == "alpha"


def test_suffix_tag_replay_of_the_founding_case_is_refused(running_daemon):
    """ carried 'use-reader-independent-read' and was claimed by alpha."""
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, _goal(GID, title="Delta read of the use reader",
                       tags=["use-reader-independent-read", "delta-read"],
                       description="An independent read (not alpha, not the author)."))

    status, body = _claim(port, GID, agent="alpha")
    assert status == 400 and body.get("error") == "independent_read_refused", body
    assert not _read(world, GID).get("claimed_by")


def test_text_flag_rides_back_as_a_claim_warning(running_daemon):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, _goal(GID, title="Review: PR 901",
                       description="An independent read, not by bravo."))

    status, body = _claim(port, GID, agent="bravo")
    assert status == 200, body
    warnings = body.get("warnings") or []
    assert len(warnings) == 1 and "'bravo'" in warnings[0], body
    assert _read(world, GID)["claimed_by"] == "bravo"


def test_add_goal_stores_not_by_and_the_claim_gate_reads_it(running_daemon, monkeypatch):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, _goal(GID))
    # The roster is read from the checkout's agents root, so it differs per box: a
    # checkout holding only bravo would read not_by ["bravo"] as naming everyone.
    monkeypatch.setattr(aw, "_gate_active_agents", lambda: ["alpha", "bravo", "zeta"])

    status, body = _add_goal(port, _filing("Review: PR 902 read", not_by=["bravo"],
                                           intended_agent="either"))
    assert status == 200, body
    new_id = body["goal_id"]
    assert _read(world, new_id)["not_by"] == ["bravo"]

    status, refused = _claim(port, new_id, agent="bravo")
    assert status == 400 and refused.get("error") == "independent_read_refused", refused
    status, claimed = _claim(port, new_id, agent="alpha")
    assert status == 200, claimed


def test_add_goal_refuses_a_not_by_that_excludes_its_own_intended_agent(running_daemon):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, _goal(GID))

    status, body = _add_goal(port, _filing("Review: PR 903 read", not_by=["bravo"],
                                           intended_agent="bravo"))
    assert status == 400, body
    assert body.get("error") == "not_by_invalid", body
    assert "intended_agent 'bravo'" in body.get("detail", ""), body


# A bare string is refused by the add path's structured-field shape check before
# the pipeline runs; a list with a bad entry reaches Phase D.7.
@pytest.mark.parametrize("bad, error", [
    ("bravo", "malformed_structured_value"),
    (["Bravo Agent"], "not_by_invalid"),
    (["either"], "not_by_invalid"),
    ([3], "not_by_invalid"),
])
def test_add_goal_refuses_a_malformed_not_by(running_daemon, bad, error):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, _goal(GID))

    status, body = _add_goal(port, _filing("Review: PR 904 read", not_by=bad,
                                           intended_agent="either"))
    assert status == 400, body
    assert body.get("error") == error, body


def test_add_goal_refuses_a_not_by_naming_every_agent(running_daemon, monkeypatch):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, _goal(GID))
    # The conftest pins `_valid_intended_agents` to a fixed fleet roster () and the
    # gate reads that name, so patch it: a patch of `_gate_active_agents` sits below the pin,
    # never reaches the gate, and the refusal under test never fires.
    monkeypatch.setattr(aw, "_valid_intended_agents", lambda: {"alpha", "bravo", "either"})

    status, body = _add_goal(port, _filing("Review: PR 905 read", not_by=["alpha", "bravo"],
                                           intended_agent="either"))
    assert status == 400, body
    assert body.get("error") == "not_by_invalid", body
    assert "every active agent" in body.get("detail", ""), body


def test_router_never_routes_to_an_excluded_agent(running_daemon, monkeypatch):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, _goal(GID))
    monkeypatch.setattr(aw, "_gate_active_agents", lambda: ["alpha", "bravo", "zeta"])
    monkeypatch.setattr(aw, "_cap_route_eval", lambda *a, **k: {
        "intended_agent": "bravo", "confidence": 0.9, "rationale": "test route"})

    status, body = _add_goal(port, _filing("Review: PR 906 read", not_by=["bravo"]))
    assert status == 200, body
    assert _read(world, body["goal_id"])["intended_agent"] == "either"
    assert any("routing chose 'bravo'" in w for w in body.get("warnings") or []), body


def test_add_goal_warns_when_text_excludes_an_agent_but_not_by_is_absent(running_daemon, monkeypatch):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, _goal(GID))
    monkeypatch.setattr(aw, "_gate_active_agents", lambda: ["alpha", "bravo", "zeta"])

    status, body = _add_goal(port, _filing(
        "Review: PR 907 read", intended_agent="either",
        description="An independent read of the change, not by bravo."))
    assert status == 200, body
    warn = [w for w in body.get("warnings") or [] if "independent-read-gate" in w]
    assert len(warn) == 1 and 'not_by ["bravo"]' in warn[0], body


def test_empty_not_by_silences_the_add_goal_advisory(running_daemon, monkeypatch):
    """not_by [] says the text's exclusion is conditional: no advisory."""
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, _goal(GID))
    monkeypatch.setattr(aw, "_gate_active_agents", lambda: ["alpha", "bravo", "zeta"])

    status, body = _add_goal(port, _filing(
        "Review: PR 908 read", intended_agent="either", not_by=[],
        description="An independent read of the change, not by bravo."))
    assert status == 200, body
    assert not [w for w in body.get("warnings") or [] if "independent-read-gate" in w], body
    assert _read(world, body["goal_id"])["not_by"] == []


def test_aspiration_add_refuses_a_goal_with_a_malformed_not_by(running_daemon, monkeypatch):
    """The second add site (guard-4703): POST /v1/aspirations/add checks each goal
    in _validate_aspiration with the same not_by check as Phase D.7."""
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, _goal(GID))
    monkeypatch.setattr(aw, "_gate_active_agents", lambda: ["alpha", "bravo", "zeta"])

    def _aspiration(asp_id, not_by):
        return {"id": asp_id, "title": "Independent read fixture", "status": "active",
                "priority": "MEDIUM", "archived": False,
                "goals": [{"id": f"g-{asp_id[4:]}-01", "title": "Review: PR 909 read",
                           "status": "pending", "origin_signal": "user_directive",
                           "not_by": not_by}]}

    status, body = _post(port, "/v1/aspirations/add", {"source": "world"},
                         body=json.dumps(_aspiration("asp-779", ["either"])))
    assert status == 400, body
    assert "not_by entries must be agent names" in json.dumps(body), body
    status, body = _post(port, "/v1/aspirations/add", {"source": "world"},
                         body=json.dumps(_aspiration("asp-780", ["bravo"])))
    assert status == 200, body


# --- the update path: a field-scoped shape refusal --------------------------

class _StubPaths:
    project_root = Path("/nonexistent-ir-test")
    world = project_root
    meta = project_root
    agent_name = "test-agent"


class _StubCtx:
    paths = _StubPaths()
    headers: dict = {}


def _gate_body(resp):
    if resp is None:
        return {}
    raw = resp.body.decode("utf-8") if isinstance(resp.body, (bytes, bytearray)) else resp.body
    return json.loads(raw) if isinstance(raw, str) else raw


@pytest.mark.parametrize("bad", [["Bravo Agent"], ["either"], [None], {"bravo": 1}])
def test_update_goal_refuses_a_malformed_not_by(bad):
    resp, _ref, _cap = aw._run_update_goal_gates(_StubCtx(), "g-000-01", "not_by", bad)
    assert resp is not None and resp.status == 400, bad
    assert _gate_body(resp).get("error") in ("not_by_invalid", "malformed_structured_value"), bad


@pytest.mark.parametrize("good", [None, [], ["bravo"], ["alpha", "zeta"]])
def test_update_goal_accepts_a_well_formed_not_by(good):
    resp, _ref, _cap = aw._run_update_goal_gates(_StubCtx(), "g-000-01", "not_by", good)
    assert _gate_body(resp).get("error") not in ("not_by_invalid", "malformed_structured_value"), good
