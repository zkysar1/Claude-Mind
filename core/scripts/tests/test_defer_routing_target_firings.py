"""Firing rows for the defer-routing-target gate ().

g-393-14 found 146 deferred goals in 30 days and no firing row for this gate. The gate
refused, advised and passed on the live path and logged nothing: evaluate() is pure, and no
call site wrote a row. The 271 rows the store holds under this gate_id are all from
2026-09-04, the day the gate was built, from a draft that logged inside evaluate(); that
version was never committed (git log -S_gate_log on the module returns nothing).

log_decision() is the row writer and the call sites that DECIDE call it. It is not inside
evaluate() because the daemon calls evaluate() twice per write (the refusal before the lock,
the advisories after it), which would count every write twice. This file reads the rows
back for every branch of the decision map and drives the CLI door (aspirations.py
update-goal) end to end. The daemon door is driven in
mind_api/tests/test_gate_firings_live_paths.py.

Under pytest the firing log is a no-op unless GATE_LOG_ALLOW_PYTEST is set, and then it
writes only below the temp root (g-248-102, g-115-13537), so every test uses tmp_path.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
REPO = SCRIPTS.parent.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _gate_log  # noqa: E402
from gates.defer_routing_target import GATE_ID, evaluate, log_decision  # noqa: E402

ROSTER = ["alpha", "bravo", "charlie", "delta", "echo", "foxtrot", "omni", "zeta"]

# The pin columns are abridged (and genericized) from the live pin-001 and keep its
# shape: an in-lane list that includes "promotion" and an out-of-lane list that includes
# "server" is what makes the  text `ambiguous` instead of out-of-lane
# (test_defer_routing_target.py).
REGISTRY = """
## Standing User Grants

| id | scope | granted | source | quote | expires |
|----|-------|---------|--------|-------|---------|
| grant-001 | commit, push (all repos) | 2026-04-20 | user email | "go ahead" | never |
| grant-007 | product-repo PR merge - agent may merge product-estate PRs | 2026-07-18 | user | "q" | never |

## Standing Lane Pins

| id | agent | in lane | out of lane | set | source | authority | review |
|----|-------|---------|-------------|-----|--------|-----------|--------|
| pin-001 | foxtrot | RUN WORLDS: agent-initiated no-player sessions on dev+ppe+prod; in-session verification; session-log capture; Studio-host provisioning; promotion per grant-008; own agent hygiene | ALL CODE work: server Lua, client Lua, workflows, analyzers, env-server, framework scripts, shared-filesystem log analysis, web-API probes | 2026-08-06 | user directive | user directive only | 2026-11-04 |

## Something Else
"""

PLAIN = "precondition_unmet: the 7-day measurement window closes 2026-09-10."
KNOWN_GRANT = "precondition_unmet: waiting on the window; grant-007 does not cover it."
IN_LANE = ("precondition_unmet: routed to foxtrot to run a no-player session on dev "
           "with in-session verification.")
OWNER_PHRASE = ("precondition_unmet: the digest cannot send until an upstream owner "
                "restores handle reservations in product-accounts.")
AMBIGUOUS = ("precondition_unmet: the dev->main promotion of Acme-Environment-Server "
             "is routed to foxtrot under grant-007.")
UNKNOWN_GRANT = "precondition_unmet: authorised under grant-099, awaiting the window."
OUT_OF_LANE = "precondition_unmet: routed to foxtrot — rewrite the framework scripts."
GOAL_ID = "g-900-01"


@pytest.fixture(autouse=True)
def _firing_log_on(monkeypatch):
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    # guard-955: a direct append into the tmp meta dir, never the own-cloud spool
    monkeypatch.setenv("STORAGE_BACKEND", "local")


@pytest.fixture
def world(tmp_path):
    w = tmp_path / "world"
    (w / "conventions").mkdir(parents=True)
    (w / "conventions" / "capability-routing.md").write_text(REGISTRY, encoding="utf-8")
    return w


@pytest.fixture
def meta(tmp_path):
    m = tmp_path / "meta"
    m.mkdir()
    return m


def _rows(meta):
    out = []
    for path in _gate_log.firings_paths(meta):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                if r.get("gate_id") == GATE_ID:
                    out.append(r)
    return out


@pytest.mark.parametrize("text, override, decision, path, trigger", [
    (PLAIN, None, "noop", "no_claims", None),
    (KNOWN_GRANT, None, "pass", "claims_allowed", None),
    (IN_LANE, None, "pass", "claims_allowed", None),
    (OWNER_PHRASE, None, "pass", "advisory", "owner_phrase"),
    (AMBIGUOUS, None, "pass", "advisory", "pin_ambiguous"),
    (UNKNOWN_GRANT, None, "block", "refused", "grant_unknown"),
    (OUT_OF_LANE, None, "block", "refused", "agent_out_of_lane"),
    (UNKNOWN_GRANT, "owner directed this routing", "override", "refused_overridden", "grant_unknown"),
    ("   ", None, "noop", "skipped", None),
])
def test_each_branch_of_the_decision_map_writes_exactly_one_row(
        world, meta, text, override, decision, path, trigger):
    result = evaluate(GOAL_ID, text, world_dir=world, roster=ROSTER)
    log_decision(GOAL_ID, result, override=override, caller="test", meta_dir=meta, agent_name="alpha")
    rows = _rows(meta)
    assert len(rows) == 1, rows
    row = rows[0]
    assert row["decision"] == decision, row
    assert row["extra"]["decision_path"] == path, row
    assert row.get("trigger_matched") == trigger, row
    assert row["agent"] == "alpha" and row["caller"] == "test"
    assert row["payload_hash"] == _gate_log._hash_payload(GOAL_ID)
    assert row["extra"]["advisories"] == len(result["advisories"])
    assert row["extra"]["agent_targets"] == len(result["agent_targets"])
    assert row["extra"]["grant_citations"] == len(result["grant_citations"])
    assert row.get("override_reason") == (override if decision == "override" else None)


def test_a_failed_evaluation_logs_fail_open_with_its_error(meta):
    log_decision(GOAL_ID, None, error=RuntimeError("boom"), caller="test", meta_dir=meta,
                 agent_name="alpha")
    [row] = _rows(meta)
    assert row["decision"] == "fail_open"
    assert row["gate_error"] == "RuntimeError: boom"
    assert row["extra"]["decision_path"] == "evaluate_failed"


def test_log_decision_never_raises_on_a_malformed_result(meta):
    assert log_decision(GOAL_ID, {"refuse": True, "grant_citations": [42]}, meta_dir=meta) is None
    assert _rows(meta) == []


def test_log_decision_leaves_the_result_untouched(world, meta):
    result = evaluate(GOAL_ID, UNKNOWN_GRANT, world_dir=world, roster=ROSTER)
    before = json.dumps(result, sort_keys=True)
    log_decision(GOAL_ID, result, override="why", meta_dir=meta)
    assert json.dumps(result, sort_keys=True) == before


def test_a_grant_cited_with_no_readable_registry_passes_as_allowed_not_held(tmp_path, meta):
    result = evaluate(GOAL_ID, KNOWN_GRANT, world_dir=tmp_path / "no-world", roster=ROSTER)
    assert [g["known"] for g in result["grant_citations"]] == [None], "the grant was not checked"
    log_decision(GOAL_ID, result, caller="test", meta_dir=meta)
    [row] = _rows(meta)
    assert (row["decision"], row["extra"]["decision_path"]) == ("pass", "claims_allowed")


# --- the CLI door: aspirations.py update-goal, end to end in a tmp world -------------

def _cli_world(tmp_path):
    world = tmp_path / "world"
    (world / "conventions").mkdir(parents=True)
    (world / "conventions" / "capability-routing.md").write_text(REGISTRY, encoding="utf-8")
    goal = {
        "id": GOAL_ID, "title": "Goal that gets a defer", "description": "x" * 100,
        "status": "pending", "priority": "MEDIUM", "blocked_by": [],
        "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
        "origin_signal": "user_directive", "participants": ["agent"],
    }
    asp = {"id": "asp-900", "title": "CLI door", "motivation": "Pin that the CLI door logs",
           "scope": "project", "priority": "MEDIUM", "status": "active",
           "created": "2026-09-01T00:00:00", "goals": [goal]}
    (world / "aspirations.jsonl").write_text(json.dumps(asp) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    meta = tmp_path / "meta"
    meta.mkdir()
    return world, meta


def _cli_defer(tmp_path, world, meta, text, *extra):
    env = dict(os.environ)
    env.pop("MIND_SID", None)
    env.update({
        "MIND_WORLD": str(world), "MIND_META": str(meta), "MIND_AGENT": "alpha",
        "STORAGE_BACKEND": "local", "GATE_LOG_ALLOW_PYTEST": "1",
        "RUNTIME_DIR": str(tmp_path / "rt"),
    })
    return subprocess.run(
        [sys.executable, str(SCRIPTS / "aspirations.py"), "--source", "world", "update-goal",
         GOAL_ID, "defer_reason", text, *extra],
        capture_output=True, text=True, env=env, cwd=str(REPO), timeout=180)


def _stored_defer(world):
    for line in (world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines():
        for g in json.loads(line).get("goals", []):
            if g["id"] == GOAL_ID:
                return g.get("defer_reason")
    raise AssertionError("goal vanished")


def test_cli_door_a_refused_defer_logs_one_block_row(tmp_path):
    world, meta = _cli_world(tmp_path)
    proc = _cli_defer(tmp_path, world, meta, UNKNOWN_GRANT)
    assert proc.returncode == 1, (proc.stdout, proc.stderr)
    assert "grant-099" in proc.stderr
    assert _stored_defer(world) in (None, "")
    [row] = _rows(meta)
    assert (row["decision"], row["trigger_matched"]) == ("block", "grant_unknown")
    assert row["caller"] == "aspirations.py:cmd_update_goal" and row["agent"] == "alpha"


def test_cli_door_force_defer_logs_one_override_row(tmp_path):
    world, meta = _cli_world(tmp_path)
    proc = _cli_defer(tmp_path, world, meta, UNKNOWN_GRANT, "--force-defer", "owner directed this")
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert _stored_defer(world) == UNKNOWN_GRANT
    [row] = _rows(meta)
    assert row["decision"] == "override" and row["override_reason"] == "owner directed this"


def test_cli_door_an_ordinary_defer_logs_one_noop_row(tmp_path):
    world, meta = _cli_world(tmp_path)
    proc = _cli_defer(tmp_path, world, meta, PLAIN)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert _stored_defer(world) == PLAIN
    [row] = _rows(meta)
    assert (row["decision"], row["extra"]["decision_path"]) == ("noop", "no_claims")


def test_cli_door_a_defer_with_an_advisory_logs_one_row_though_evaluate_runs_twice(tmp_path):
    world, meta = _cli_world(tmp_path)
    proc = _cli_defer(tmp_path, world, meta, OWNER_PHRASE)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert "defer-routing-target" in proc.stderr, "the advisory still reaches the caller"
    [row] = _rows(meta)
    assert (row["decision"], row["extra"]["decision_path"], row["extra"]["advisories"]) == ("pass", "advisory", 1)
