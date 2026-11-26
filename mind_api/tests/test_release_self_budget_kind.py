""": a not-due release whose reason names the releaser's OWN context budget is
recorded as kind other.

A not-due release hides the goal from every box for 2 h and renews a structured defer's
clock; a Body's window is a fact about that Body, so `other` (the releasing box skips the
goal for 1 h) is the kind the worker loop asks for. The predicate is the defer gate's own
(gates/defer_self_budget.budget_phrases, pinned in core/scripts/tests). This file pins the
retype helper and the live endpoint: the stored kind, the audit field, the caller-visible
warning, and that a budget release no longer renews a defer while a real gate still does.
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "core" / "scripts"))

from mind_api.src.endpoints import aspirations_write as aw  # noqa: E402

BUDGET = ("Released unstarted by choice, not incapacity: zone tight, 30,000 tokens to "
          "compaction, so a Body with a fresh window takes it.")
REAL_GATE = "Not due: the deploy this goal reads has not landed yet; gated to 23:00Z."
WORKER_SID = "77777777-aaaa-bbbb-cccc-777777777777"
OLD_SET_AT = "2026-11-20T10:00:00"


# --- the helper --------------------------------------------------------------------

def test_a_budget_not_due_release_becomes_other_with_a_visible_note():
    kind, note = aw._self_budget_release_kind("not-due", BUDGET)
    assert kind == "other"
    assert "recorded as other" in note and "'zone tight'" in note
    assert "--reason-kind other" in note


def test_a_not_due_release_naming_a_real_gate_stays_not_due():
    assert aw._self_budget_release_kind("not-due", REAL_GATE) == ("not-due", None)
    assert aw._self_budget_release_kind("not-due", "") == ("not-due", None)


def test_every_other_kind_is_left_alone_even_with_the_budget_phrase():
    for k in ("locus", "capability", "role", "progress", "other", None):
        assert aw._self_budget_release_kind(k, BUDGET) == (k, None)


def test_a_predicate_error_keeps_the_kind(monkeypatch):
    import gates.defer_self_budget as g

    def boom(text):
        raise RuntimeError("no predicate")
    monkeypatch.setattr(g, "budget_phrases", boom)
    assert aw._self_budget_release_kind("not-due", BUDGET) == ("not-due", None)


# --- the live endpoint ---------------------------------------------------------------

def _post(port, query):
    qs = urllib.parse.urlencode(query)
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/aspirations/release?{qs}",
                                 data=None, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", "alpha")
    req.add_header("X-Mind-Body-Role", "worker")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _seed(world: Path, *, defer=None):
    goal = {"id": "g-001-01", "title": "Claimed", "status": "in-progress",
            "recurring": False, "claimed_by": "alpha",
            "claimed_at": "2026-11-24T20:00:00", "claimed_by_sid": WORKER_SID}
    if defer:
        goal.update(defer_reason=defer, defer_reason_set_at=OLD_SET_AT)
    asp = {"id": "asp-001", "title": "Test release", "status": "active", "priority": "LOW",
           "archived": False, "goals": [goal],
           "progress": {"completed_goals": 0, "total_goals": 1, "recurring_goals": 0}}
    (world / "aspirations.jsonl").write_text(json.dumps(asp) + "\n", encoding="utf-8")


def _goal(world: Path) -> dict:
    line = (world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines()[0]
    return json.loads(line)["goals"][0]


def _release(port, reason, kind="not-due"):
    code, body = _post(port, {"id": "g-001-01", "sid": WORKER_SID, "source": "world",
                              "reason": reason, "reason_kind": kind})
    assert code == 200, body
    return json.loads(body)


def test_the_endpoint_stores_a_budget_not_due_release_as_other(running_daemon):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world)
    resp = _release(port, BUDGET)
    entry = _goal(world)["release_negatives"][-1]
    assert entry["kind"] == "other" and entry["kind_requested"] == "not-due"
    assert entry["reason"] == BUDGET, "the reason is stored as written"
    assert any("recorded as other" in w for w in resp["warnings"]), resp["warnings"]
    assert "claimed_by" not in _goal(world), "the release itself still lands"


def test_a_budget_release_no_longer_renews_a_structured_defer(running_daemon):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, defer="precondition_unmet: the deploy lands first")
    _release(port, BUDGET)
    assert _goal(world)["defer_reason_set_at"] == OLD_SET_AT


def test_a_real_not_due_release_is_kept_and_still_renews_the_defer(running_daemon):
    project_root, port = running_daemon
    world = project_root / "world"
    _seed(world, defer="precondition_unmet: the deploy lands first")
    resp = _release(port, REAL_GATE)
    goal = _goal(world)
    entry = goal["release_negatives"][-1]
    assert entry["kind"] == "not-due" and "kind_requested" not in entry
    assert goal["defer_reason_set_at"] != OLD_SET_AT, "the g-115-12257 renewal still fires"
    assert not resp.get("warnings")
