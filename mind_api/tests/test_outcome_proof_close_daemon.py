"""Daemon lane of the outcome-proof close gate (core/scripts/gates/outcome_proof.py).

The predicate itself is pinned in core/scripts/tests/test_outcome_ledger.py. This
file proves the three daemon doors that complete an aspiration (complete,
complete-intent, and update with status=completed) refuse a proving lane of an
OPEN outcome, that force=true is not a way past it, and that the per-gate header
and the bulk override let the close through with an audit record in
world/override-bypass-ledger.jsonl. With no ledger every door behaves as before.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

GATE = "outcome-proof-close-gate"
ACCEPTANCE = "Observed twice unprompted in normal operation."
LEDGER = (
    "outcomes:\n"
    "  - id: oc-001\n"
    "    statement: A fixture capability is demonstrated end to end.\n"
    "    serves: Fixture vision line.\n"
    "    required_level: organic\n"
    "    level: instructed\n"
    f"    acceptance: {ACCEPTANCE}\n"
    "    proven_by: [asp-001]\n"
)


def _post(port, path, query, body=None, *, agent="alpha", headers=None):
    qs = urllib.parse.urlencode(query)
    url = f"http://127.0.0.1:{port}{path}?{qs}" if qs else f"http://127.0.0.1:{port}{path}"
    data = body if isinstance(body, bytes) else (body.encode("utf-8") if body else None)
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    if agent:
        req.add_header("X-Mind-Agent", agent)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _read_jsonl(path: Path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


def _seed(world: Path, asp, *, ledger=True):
    (world / "aspirations.jsonl").write_text(json.dumps(asp) + "\n", encoding="utf-8")
    if ledger:
        (world / "knowledge").mkdir(parents=True, exist_ok=True)
        (world / "knowledge" / "outcomes.yaml").write_text(LEDGER, encoding="utf-8")


def _asp_all_completed(asp_id="asp-001"):
    return {
        "id": asp_id, "title": "Proof lane", "status": "active", "priority": "LOW",
        "archived": False, "scope": "sprint",
        "goals": [{"id": "g-001-01", "title": "Done 1", "status": "completed", "recurring": False},
                  {"id": "g-001-02", "title": "Done 2", "status": "completed", "recurring": False}],
        "progress": {"completed_goals": 2, "total_goals": 2, "recurring_goals": 0},
    }


def _live_status(world: Path):
    return [(a["id"], a["status"]) for a in _read_jsonl(world / "aspirations.jsonl")]


def _refused(status, body):
    assert status == 400, f"expected the gate's 400, got {status}: {body}"
    resp = json.loads(body)
    assert resp["error"] == "outcome_unproven" and resp["gate"] == GATE
    assert "oc-001" in resp["message"] and ACCEPTANCE in resp["message"]
    return resp


def test_complete_refuses_the_proving_lane_and_force_is_not_a_way_past(running_daemon):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, _asp_all_completed())
    _refused(*_post(port, "/v1/aspirations/complete", {"asp_id": "asp-001", "source": "world"}))
    _refused(*_post(port, "/v1/aspirations/complete",
                    {"asp_id": "asp-001", "source": "world", "force": "true"}))
    assert _live_status(world) == [("asp-001", "active")]
    assert _read_jsonl(world / "aspirations-archive.jsonl") == []
    assert _read_jsonl(world / "override-bypass-ledger.jsonl") == []


def test_the_per_gate_header_closes_it_and_is_audited(running_daemon):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, _asp_all_completed())
    status, body = _post(port, "/v1/aspirations/complete", {"asp_id": "asp-001", "source": "world"},
                         headers={"X-Mind-Override-Outcome-Proof": "owner accepted the demo"})
    assert status == 200, body
    resp = json.loads(body)
    assert resp["aspiration"]["status"] == "completed"
    assert any("refusal overridden" in w for w in resp["warnings"] or [])
    recs = _read_jsonl(world / "override-bypass-ledger.jsonl")
    assert len(recs) == 1, recs
    rec = recs[0]
    assert (rec["gate"], rec["asp_id"], rec["outcome_ids"]) == (GATE, "asp-001", ["oc-001"])
    assert rec["justification"] == "owner accepted the demo"
    assert rec["context"]["caller"] == "aspirations_write.py:complete"
    assert "slots_filled" not in rec


def test_the_bulk_override_fills_the_slot_and_records_the_blast_radius(running_daemon):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, _asp_all_completed())
    status, body = _post(port, "/v1/aspirations/complete", {"asp_id": "asp-001", "source": "world"},
                         headers={"X-Mind-Override-All": "one reason for every gate"})
    assert status == 200, body
    recs = _read_jsonl(world / "override-bypass-ledger.jsonl")
    bulk = [r for r in recs if "slots_filled" in r]
    gate = [r for r in recs if r.get("gate") == GATE]
    assert len(bulk) == 1 and "override_outcome_proof" in bulk[0]["slots_filled"]
    assert GATE in bulk[0]["gate_ids"] and not bulk[0].get("gate_ids_unmapped")
    assert len(gate) == 1 and gate[0]["justification"] == "one reason for every gate"


def test_update_with_status_completed_is_the_same_door(running_daemon):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, _asp_all_completed())
    q = {"asp_id": "asp-001", "source": "world"}
    _refused(*_post(port, "/v1/aspirations/update", q, body=json.dumps({"status": "completed"})))
    assert _live_status(world) == [("asp-001", "active")]
    # Control: any other field still writes through this door.
    status, body = _post(port, "/v1/aspirations/update", q, body=json.dumps({"priority": "HIGH"}))
    assert status == 200, body
    assert _read_jsonl(world / "aspirations.jsonl")[0]["priority"] == "HIGH"


def test_complete_intent_is_the_same_door(running_daemon):
    project_root, port = running_daemon
    world = project_root / "world"
    cfg = project_root / "core" / "config" / "aspirations.yaml"
    if not cfg.exists():
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text("intent_satisfaction:\n  min_evidence_by_scope:\n    sprint: 2\n"
                       "    project: 3\n    initiative: 5\n", encoding="utf-8")
    asp = _asp_all_completed()
    asp["motivation"] = "Demonstrate the fixture capability end to end in normal operation"
    for g in asp["goals"]:
        g["verification"] = {"outcomes": ["observed working"]}   # intent evidence needs them
    asp["goals"].append({"id": "g-001-03", "title": "Leftover", "status": "pending",
                         "recurring": False})
    _seed(world, asp)
    intent = {"evidence_goal_ids": ["g-001-01", "g-001-02"],
              "rationale": "The fixture capability was demonstrated end to end and verified twice",
              "superseded_goal_ids": ["g-001-03"]}
    _refused(*_post(port, "/v1/aspirations/complete-intent", {"asp_id": "asp-001"},
                    body=json.dumps(intent)))
    assert _live_status(world) == [("asp-001", "active")]
    # Control: the same request is valid once the ledger is gone, so the 400 was the gate's.
    (world / "knowledge" / "outcomes.yaml").unlink()
    status, body = _post(port, "/v1/aspirations/complete-intent", {"asp_id": "asp-001"},
                         body=json.dumps(intent))
    assert status == 200, body


def test_without_a_ledger_complete_behaves_as_before(running_daemon):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, _asp_all_completed(), ledger=False)
    status, body = _post(port, "/v1/aspirations/complete", {"asp_id": "asp-001", "source": "world"})
    assert status == 200, body
    assert _read_jsonl(world / "override-bypass-ledger.jsonl") == []
