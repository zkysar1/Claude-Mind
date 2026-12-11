"""Live-path firing rows for the two gates  found silent ().

The daemon is the live path (guard-547, guard-742): every aspirations-complete.sh and
aspirations-update-goal.sh call arrives here, so these tests drive the real handlers over
HTTP against a tmp world and read the rows back from the tmp meta dir.

aspiration-supply-close-gate. g-393-14 counted 389 completed GOALS as its positive control,
but the gate fires on ASPIRATION completions, never on goal completions. Its window holds 4
aspiration completions, none carries a needle, and the needle-less branch logged nothing.
The tests pin both halves: finishing a goal leaves no close-gate row, finishing an
aspiration leaves exactly one, and every decision of the endpoint (noop, block, override,
pass) is read back.

defer-routing-target. The gate refused, advised and passed with no row. One row per write
is pinned even though evaluate() runs twice per daemon write (the refusal, then the
advisories), and a gate that raises, or a log that raises, never costs the write.

Under pytest the firing log is a no-op unless GATE_LOG_ALLOW_PYTEST is set, and then it
writes only below the temp root (g-248-102, g-115-13537).
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

CLOSE_GATE = "aspiration-supply-close-gate"
DEFER_GATE = "defer-routing-target"
HOLDER_SID = "sid-holder-0001"

NEEDLE = "weekly ranked digest of open items backed by documented evidence per item"
GOOD_STATEMENT = ("Every week the operator now receives a ranked digest of the open items, each one "
                  "backed by the documented evidence for that item.")
ARTIFACT = "reports/weekly-digest.md"

_ROUTING_REGISTRY = """
## Standing User Grants

| id | scope | granted | source | quote | expires |
|----|-------|---------|--------|-------|---------|
| grant-007 | product-repo PR merge | 2026-07-18 | user | "q" | never |

## Standing Lane Pins

| id | agent | in lane | out of lane | set | source | authority | review |
|----|-------|---------|-------------|-----|--------|-----------|--------|
| pin-001 | bravo | RUN WORLDS: no-player sessions on dev; in-session verification | ALL CODE work: framework scripts, analyzers, env-server | 2026-08-06 | user directive | user directive only | 2026-11-04 |
"""


@pytest.fixture(autouse=True)
def _firing_log_on(monkeypatch):
    # The in-process daemon shares this env and writes to the hermetic fixture's meta dir.
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")


@pytest.fixture
def routing_roster(monkeypatch):
    """Pin the active-agent roster the defer-routing gate reads, so pin-001 can name bravo."""
    import _agents
    monkeypatch.setattr(_agents, "get_active_agents", lambda: ("alpha", "bravo"))


def _post(port, path, query, body=None, *, agent="alpha", headers=None):
    qs = urllib.parse.urlencode(query)
    url = f"http://127.0.0.1:{port}{path}?{qs}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    if agent:
        req.add_header("X-Mind-Agent", agent)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def _rows(project_root, gate_id):
    import _gate_log
    out = []
    for path in _gate_log.firings_paths(project_root / "meta"):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                if r.get("gate_id") == gate_id:
                    out.append(r)
    return out


# --- aspiration-supply-close-gate: POST /v1/aspirations/complete[-intent] -------------

def _asp(asp_id, *, needle=True, goals=None):
    n = asp_id[4:]
    asp = {
        "id": asp_id, "title": "Open-item digest while the feed is blocked",
        "origin_signal": "all_blocked_gap" if needle else "user_directive",
        "status": "active", "priority": "MEDIUM", "archived": False, "scope": "sprint",
        "motivation": "Build the digest of open items for the operator.",
        "goals": goals if goals is not None else [
            {"id": f"g-{n}-01", "title": "Compile the open items", "status": "completed",
             "recurring": False}],
        "progress": {"completed_goals": 1, "total_goals": 1, "recurring_goals": 0},
    }
    if needle:
        asp["supply_evidence"] = {"gap": "No ranked list of open items exists for the operator.",
                                  "needle": NEEDLE, "needle_by": "2026-09-14", "checked": ["asp-024"]}
    return asp


def _seed_world(world: Path, *asps):
    (world / "aspirations.jsonl").write_text(
        "".join(json.dumps(a, ensure_ascii=True) + "\n" for a in asps), encoding="utf-8")


def _complete(port, asp_id, *, query=None, body=None, headers=None):
    return _post(port, "/v1/aspirations/complete",
                 {"asp_id": asp_id, "source": "world", **(query or {})}, body, headers=headers)


def _ensure_intent_config(project_root: Path):
    cfg_dir = project_root / "core" / "config"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = cfg_dir / "aspirations.yaml"
    if not cfg_path.exists():
        cfg_path.write_text("intent_satisfaction:\n  min_evidence_by_scope:\n    sprint: 2\n"
                            "    project: 3\n    initiative: 5\n", encoding="utf-8")


def test_completing_an_aspiration_with_no_needle_logs_one_noop_row(running_daemon):
    root, port = running_daemon
    _seed_world(root / "world", _asp("asp-031", needle=False))
    status, body = _complete(port, "asp-031")
    assert status == 200, body
    assert body["aspiration"]["status"] == "completed", "the decision is unchanged: it still closes"
    [row] = _rows(root, CLOSE_GATE)
    assert (row["decision"], row["agent"]) == ("noop", "alpha")
    assert row["extra"] == {"gated": False, "decision_path": "no_needle"}


def test_finishing_a_goal_leaves_no_close_gate_row_but_finishing_its_aspiration_leaves_one(running_daemon):
    """The population  got wrong: goal completions never reach this gate."""
    root, port = running_daemon
    open_goal = {"id": "g-032-02", "title": "Last goal", "status": "in-progress", "recurring": False,
                 "claimed_by": "alpha", "claimed_by_sid": HOLDER_SID, "claimed_at": "2026-11-01T00:00:00",
                 "origin_signal": "idea:x", "description": "d" * 80,
                 "verification": {"outcomes": ["the work is done"]}}
    done_goal = {"id": "g-032-01", "title": "First goal", "status": "completed", "recurring": False}
    asp = _asp("asp-032", needle=False, goals=[done_goal, open_goal])
    asp["progress"] = {"completed_goals": 1, "total_goals": 2, "recurring_goals": 0}
    _seed_world(root / "world", asp)
    status, body = _post(port, "/v1/aspirations/update-goal",
                         {"id": "g-032-02", "field": "status", "source": "world", "sid": HOLDER_SID},
                         "completed")
    assert status == 200, body
    assert _rows(root, CLOSE_GATE) == [], "a goal completion is not traffic for the aspiration close gate"
    status, body = _complete(port, "asp-032")
    assert status == 200, body
    assert len(_rows(root, CLOSE_GATE)) == 1


def test_a_refused_needle_close_logs_a_block_row(running_daemon):
    """Positive control: the endpoint's existing decisions are readable through the same reader."""
    root, port = running_daemon
    _seed_world(root / "world", _asp("asp-025"))
    status, body = _complete(port, "asp-025")
    assert status == 400 and body["error"] == "aspiration_needle_unmet", body
    [row] = _rows(root, CLOSE_GATE)
    assert (row["decision"], row["trigger_matched"]) == ("block", "needle_unaddressed")


def test_an_overridden_and_a_satisfied_close_each_log_one_row(running_daemon):
    root, port = running_daemon
    world = root / "world"
    (world / "reports").mkdir(exist_ok=True)
    (world / ARTIFACT).write_text("# Weekly digest\n", encoding="utf-8")
    _seed_world(world, _asp("asp-025"), _asp("asp-026"))
    status, body = _complete(port, "asp-025", headers={"X-Mind-Override-Supply-Close": "owner directed this close"})
    assert status == 200, body
    status, body = _complete(port, "asp-026", query={"needle_satisfied": "true"},
                             body={"statement": GOOD_STATEMENT, "artifacts": [ARTIFACT]})
    assert status == 200, body
    rows = _rows(root, CLOSE_GATE)
    assert [r["decision"] for r in rows] == ["override", "pass"], rows
    assert rows[0]["override_reason"] == "owner directed this close"


def test_complete_intent_logs_a_noop_for_a_needle_less_record(running_daemon):
    root, port = running_daemon
    _ensure_intent_config(root)
    goals = [
        {"id": "g-033-01", "title": "Compile the open items", "status": "completed",
         "recurring": False, "verification": {"outcomes": ["items listed"]}},
        {"id": "g-033-02", "title": "Rank the open items by age", "status": "completed",
         "recurring": False, "verification": {"outcomes": ["items ranked"]}},
        {"id": "g-033-03", "title": "Leftover", "status": "pending", "recurring": False},
    ]
    _seed_world(root / "world", _asp("asp-033", needle=False, goals=goals))
    block = {"evidence_goal_ids": ["g-033-01", "g-033-02"], "superseded_goal_ids": ["g-033-03"],
             "rationale": ("The digest of open items for the operator is compiled and ranked "
                           "across every source we track.")}
    status, body = _post(port, "/v1/aspirations/complete-intent", {"asp_id": "asp-033", "source": "world"}, block)
    assert status == 200, body
    [row] = _rows(root, CLOSE_GATE)
    assert (row["decision"], row["extra"]["decision_path"]) == ("noop", "no_needle")


# --- defer-routing-target: POST /v1/aspirations/update-goal field=defer_reason --------

def _seed_registry(project_root: Path) -> None:
    conv = project_root / "world" / "conventions"
    conv.mkdir(parents=True, exist_ok=True)
    (conv / "capability-routing.md").write_text(_ROUTING_REGISTRY, encoding="utf-8")


def _seed_goal(port) -> str:
    goal = {"title": "Seed", "status": "pending", "origin_signal": "user_directive",
            "description": "x" * 100}
    status, body = _post(port, "/v1/aspirations/add-goal", {"asp_id": "asp-001", "source": "world"}, goal)
    assert status in (200, 201), body
    return body["goal_id"]


def _defer(port, goal_id, text, *, headers=None):
    return _post(port, "/v1/aspirations/update-goal",
                 {"id": goal_id, "field": "defer_reason", "source": "world"}, text, headers=headers)


def _stored_defer(project_root, goal_id):
    for line in (project_root / "world" / "aspirations.jsonl").read_text(encoding="utf-8").splitlines():
        for g in json.loads(line).get("goals", []):
            if g.get("id") == goal_id:
                return g.get("defer_reason")
    raise AssertionError(f"{goal_id} vanished")


def test_a_refused_routing_to_an_out_of_lane_agent_logs_one_block_row(running_daemon, routing_roster):
    root, port = running_daemon
    _seed_registry(root)
    gid = _seed_goal(port)
    status, body = _defer(port, gid, "precondition_unmet: routed to bravo — rewrite the framework scripts.")
    assert status == 400 and body["error"] == "defer_routing_target_invalid", body
    assert _stored_defer(root, gid) in (None, ""), "the refusal still persists nothing"
    [row] = _rows(root, DEFER_GATE)
    assert (row["decision"], row["trigger_matched"]) == ("block", "agent_out_of_lane")
    assert row["caller"] == "aspirations_write.py:update_goal" and row["agent"] == "alpha"


def test_a_defer_citing_a_nonexistent_grant_logs_one_block_row(running_daemon):
    root, port = running_daemon
    _seed_registry(root)
    gid = _seed_goal(port)
    status, body = _defer(port, gid, "precondition_unmet: authorised under grant-099, awaiting the window.")
    assert status == 400, body
    [row] = _rows(root, DEFER_GATE)
    assert (row["decision"], row["trigger_matched"]) == ("block", "grant_unknown")


def test_force_defer_logs_one_override_row_with_its_reason(running_daemon, routing_roster):
    root, port = running_daemon
    _seed_registry(root)
    gid = _seed_goal(port)
    text = "precondition_unmet: routed to bravo — rewrite the framework scripts."
    status, body = _defer(port, gid, text, headers={"X-Mind-Force-Defer": "owner directed this routing"})
    assert status == 200, body
    assert _stored_defer(root, gid) == text
    [row] = _rows(root, DEFER_GATE)
    assert row["decision"] == "override" and row["override_reason"] == "owner directed this routing"


def test_an_ordinary_defer_logs_one_noop_row(running_daemon):
    """Positive control: a defer that checks nothing is still one row, never zero."""
    root, port = running_daemon
    _seed_registry(root)
    gid = _seed_goal(port)
    status, body = _defer(port, gid, "precondition_unmet: the 7-day measurement window closes 2026-09-10.")
    assert status == 200, body
    [row] = _rows(root, DEFER_GATE)
    assert (row["decision"], row["extra"]["decision_path"]) == ("noop", "no_claims")


def test_an_in_lane_routing_logs_one_pass_row(running_daemon, routing_roster):
    root, port = running_daemon
    _seed_registry(root)
    gid = _seed_goal(port)
    status, body = _defer(port, gid, "precondition_unmet: routed to bravo to run a no-player session on dev.")
    assert status == 200, body
    [row] = _rows(root, DEFER_GATE)
    assert (row["decision"], row["extra"]["decision_path"], row["extra"]["agent_targets"]) == (
        "pass", "claims_allowed", 1)


def test_an_advisory_defer_logs_one_row_though_evaluate_runs_twice(running_daemon):
    root, port = running_daemon
    _seed_registry(root)
    gid = _seed_goal(port)
    status, body = _defer(port, gid, "precondition_unmet: blocked until an upstream owner restores the row.")
    assert status == 200, body
    assert any("defer-routing-target" in w for w in body.get("warnings") or []), body
    [row] = _rows(root, DEFER_GATE)
    assert (row["decision"], row["extra"]["decision_path"], row["extra"]["advisories"]) == ("pass", "advisory", 1)
    assert row["trigger_matched"] == "owner_phrase"


def test_a_gate_that_raises_logs_fail_open_and_the_write_still_lands(running_daemon, monkeypatch):
    import gates.defer_routing_target as drt
    root, port = running_daemon
    _seed_registry(root)
    gid = _seed_goal(port)

    def boom(*_a, **_k):
        raise RuntimeError("gate exploded")

    monkeypatch.setattr(drt, "evaluate", boom)
    text = "precondition_unmet: the 7-day measurement window closes 2026-09-10."
    status, body = _defer(port, gid, text)
    assert status == 200, body
    assert _stored_defer(root, gid) == text
    [row] = _rows(root, DEFER_GATE)
    assert row["decision"] == "fail_open" and row["gate_error"] == "RuntimeError: gate exploded"


def test_a_log_that_raises_never_fails_the_write(running_daemon, monkeypatch):
    import gates.defer_routing_target as drt
    root, port = running_daemon
    _seed_registry(root)
    gid = _seed_goal(port)

    def boom(*_a, **_k):
        raise RuntimeError("log exploded")

    monkeypatch.setattr(drt, "log_decision", boom)
    text = "precondition_unmet: the 7-day measurement window closes 2026-09-10."
    status, body = _defer(port, gid, text)
    assert status == 200, body
    assert _stored_defer(root, gid) == text
    assert _rows(root, DEFER_GATE) == []


def test_a_write_to_another_field_leaves_no_row_for_this_gate(running_daemon):
    root, port = running_daemon
    _seed_registry(root)
    gid = _seed_goal(port)
    status, body = _post(port, "/v1/aspirations/update-goal",
                         {"id": gid, "field": "priority", "source": "world"}, "HIGH")
    assert status == 200, body
    assert _rows(root, DEFER_GATE) == []
