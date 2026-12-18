"""test_goal_title_integration.py — the goal-title standard on the daemon write paths.

The gate's unit tests (core/tests/gates/test_goal_title.py) exercise check() and
evaluate() alone. These pin the JOINED path on the three title writes in
mind_api/src/endpoints/aspirations_write.py: add-goal, update-goal with
field=title, and the seed goals of a new aspiration.

  1. Warn-only by default: a title that breaks the standard still lands (200)
     and the response carries the [goal-title] warning; a clean title carries
     none.
  2. One firing per check reaches the meta gate-firings store, the ledger the
     false-alarm report reads.
  3. update-goal checks ONLY a title write (guard-2475), and a goal is never a
     look-alike of itself.
  4. A rule listed in refuse_rules refuses (400 goal_title_blocked) and writes
     nothing; X-Mind-Override-Title lets the title through, and the bulk
     X-Mind-Override-All does too while recording the override_title slot.

Pattern: DaemonFixture + HTTP POST (test_approval_reference_integration.py).
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

from _daemon_fixture import DaemonFixture  # noqa: E402
import _gate_log  # noqa: E402

SEEDED_ID = "g-100-01"
SEEDED_TITLE = "Investigate: a clock time typed short in the X store"

# Every per-gate override the add pipeline knows, sent explicitly so a refusal
# test needs no bulk header (the bulk would also override the title rule).
_PER_GATE = {
    "X-Mind-Override-Signal": "test-fixture",
    "X-Mind-Override-Duplication": "test-fixture",
    "X-Mind-Override-No-Investigate": "test-fixture",
    "X-Mind-Override-Offload": "test-fixture",
    "X-Mind-Override-Deadline": "test-fixture",
}
_BULK = {"X-Mind-Override-All": "test-fixture"}


@pytest.fixture
def df(tmp_path, monkeypatch):
    """A daemon over a world holding asp-100 with one open goal, writing its
    gate firings into the fixture's (temp) meta dir."""
    monkeypatch.setenv("GATE_LOG_ALLOW_PYTEST", "1")
    world = tmp_path / "world"
    world.mkdir()
    asp = {
        "id": "asp-100", "title": "goal-title integration",
        "motivation": "Test the joined goal-title path end-to-end",
        "scope": "project", "priority": "MEDIUM", "status": "active",
        "created": "2026-12-01T00:00:00",
        "goals": [{
            "id": SEEDED_ID, "title": SEEDED_TITLE, "status": "pending",
            "priority": "MEDIUM", "participants": ["agent"],
            "description": "seeded open goal for the look-alike rule",
        }],
    }
    (world / "aspirations.jsonl").write_text(json.dumps(asp) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    (world / "team-state.yaml").write_text(
        "agent_status:\n  alpha:\n    last_active: '2026-12-01T00:00:00'\n",
        encoding="utf-8")
    agent_dir = tmp_path / "alpha"
    (agent_dir / "session").mkdir(parents=True)
    (agent_dir / "aspirations.jsonl").write_text("", encoding="utf-8")
    (agent_dir / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    with DaemonFixture(world) as fixture:
        yield fixture


def _post(port, path, query, body, headers):
    url = f"http://127.0.0.1:{port}{path}?" + "&".join(f"{k}={v}" for k, v in query.items())
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", "alpha")
    for k, v in headers.items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def _goal(title):
    return {
        "title": title, "description": "x" * 120, "priority": "MEDIUM",
        "status": "pending", "blocked_by": [], "participants": ["agent"],
        "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
        "origin_signal": "user_directive",
    }


def _add_goal(df, title, headers=_BULK):
    return _post(df.port, "/v1/aspirations/add-goal",
                 {"asp_id": "asp-100", "source": "world"}, _goal(title), headers)


def _update(df, field, value, headers=None):
    return _post(df.port, "/v1/aspirations/update-goal",
                 {"id": SEEDED_ID, "field": field, "source": "world"}, value, headers or {})


def _add_aspiration(df, titles, headers=_BULK):
    body = {"title": "goal-title seeds", "motivation": "seed-goal fixture",
            "scope": "sprint", "priority": "MEDIUM", "status": "active",
            "origin_signal": "user_directive", "goals": [_goal(t) for t in titles]}
    return _post(df.port, "/v1/aspirations/add", {"source": "world"}, body, headers)


def _title_warnings(resp):
    return [w for w in (resp.get("warnings") or []) if w.startswith("[goal-title]")]


def _firings(df):
    rows = []
    for p in _gate_log.firings_paths(df.project_root / "meta"):
        rows += [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines()
                 if ln.strip()]
    return [r for r in rows if r.get("gate_id") == "goal-title"]


def _store_titles(df):
    titles = []
    for line in (df.world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            titles += [g.get("title") for g in json.loads(line).get("goals", [])]
    return titles


def _refuse(df, *rules):
    cfg = df.project_root / "core" / "config"
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / "goal-titles.yaml").write_text(f"refuse_rules: [{', '.join(rules)}]\n",
                                          encoding="utf-8")


# --- warn-only (the shipped default) ---------------------------------------------

def test_add_goal_warns_but_files_a_title_that_breaks_the_standard(df):
    status, resp = _add_goal(df, "Phase 2: build the export step for g-123-45")
    assert status == 200, resp
    assert resp["goal"]["title"] == "Phase 2: build the export step for g-123-45"
    (warning,) = _title_warnings(resp)
    assert "verb-first" in warning and "goal-id" in warning and "Warning only" in warning
    (firing,) = _firings(df)
    assert firing["decision"] == "pass"
    assert firing["trigger_matched"] == "verb-first,goal-id"
    assert firing["caller"] == "aspirations_write:add-goal"
    assert firing["extra"]["title"] == "Phase 2: build the export step for g-123-45"


def test_add_goal_clean_title_has_no_warning_and_logs_a_noop(df):
    status, resp = _add_goal(df, "Build the export step")
    assert status == 200, resp
    assert _title_warnings(resp) == []
    assert [f["decision"] for f in _firings(df)] == ["noop"]


def test_add_goal_look_alike_compares_with_open_goals(df):
    status, resp = _add_goal(df, "Investigate: a clock time typed short in the Y store")
    assert status == 200, resp
    (warning,) = _title_warnings(resp)
    assert "look-alike" in warning


def test_update_goal_checks_only_title_writes(df):
    status, resp = _update(df, "priority", "HIGH")
    assert status == 200, resp
    assert _title_warnings(resp) == [] and _firings(df) == []

    status, resp = _update(df, "title", "The export step is broken")
    assert status == 200, resp
    (warning,) = _title_warnings(resp)
    assert "verb-first" in warning
    (firing,) = _firings(df)
    assert firing["caller"] == "aspirations_write:update-goal"
    assert firing["extra"]["goal_id"] == SEEDED_ID


def test_update_goal_never_matches_a_goal_against_itself(df):
    status, resp = _update(df, "title", SEEDED_TITLE + ", again")
    assert status == 200, resp
    assert not any("look-alike" in w for w in _title_warnings(resp))


def test_add_aspiration_compares_seed_goals_with_each_other(df):
    status, resp = _add_aspiration(df, ["Measure the nightly sweep runtime on box A",
                                        "Measure the nightly sweep runtime on box B"])
    assert status == 200, resp
    (warning,) = _title_warnings(resp)
    assert "look-alike" in warning
    assert [f["caller"] for f in _firings(df)] == ["aspirations_write:add-aspiration"] * 2


# --- refuse mode (a rule listed in refuse_rules) -------------------------------------

def test_refusing_rule_blocks_add_goal_and_writes_nothing(df):
    _refuse(df, "goal-id")
    status, resp = _add_goal(df, "Fix the retry for g-123-45", headers=_PER_GATE)
    assert status == 400, resp
    assert resp["error"] == "goal_title_blocked" and resp["gate"] == "goal-title"
    assert resp["gate_output"]["refusing_rules"] == ["goal-id"]
    assert "Fix the retry for g-123-45" not in _store_titles(df)
    assert [f["decision"] for f in _firings(df)] == ["block"]


def test_override_title_lets_a_refused_title_through(df):
    _refuse(df, "goal-id")
    headers = dict(_PER_GATE, **{"X-Mind-Override-Title": "the id is the subject"})
    status, resp = _add_goal(df, "Fix the retry for g-123-45", headers=headers)
    assert status == 200, resp
    assert "Fix the retry for g-123-45" in _store_titles(df)
    (firing,) = _firings(df)
    assert firing["decision"] == "override"
    assert firing["override_reason"] == "the id is the subject"


def test_bulk_override_lets_it_through_and_records_the_slot(df):
    _refuse(df, "goal-id")
    status, resp = _add_goal(df, "Fix the retry for g-123-45", headers=_BULK)
    assert status == 200, resp
    ledger = df.world / "override-bypass-ledger.jsonl"
    rows = [json.loads(ln) for ln in ledger.read_text(encoding="utf-8").splitlines()
            if ln.strip()]
    assert any("override_title" in r.get("slots_filled", []) and "goal-title" in r["gate_ids"]
               for r in rows), rows


def test_refusing_rule_blocks_a_title_update(df):
    _refuse(df, "goal-id")
    status, resp = _update(df, "title", "Fix the retry for g-123-45")
    assert status == 400, resp
    assert resp["error"] == "goal_title_blocked"
    assert SEEDED_TITLE in _store_titles(df)
    status, resp = _update(df, "title", "Fix the retry for g-123-45",
                           headers={"X-Mind-Override-Title": "the id is the subject"})
    assert status == 200, resp
    assert "Fix the retry for g-123-45" in _store_titles(df)


def test_refusing_rule_rejects_the_whole_aspiration(df):
    _refuse(df, "goal-id")
    headers = dict(_PER_GATE, **{"X-Mind-Override-Supply": "test-fixture"})
    status, resp = _add_aspiration(df, ["Build the export step", "Fix the retry for g-123-45"],
                                   headers=headers)
    assert status == 400, resp
    assert resp["error"] == "goal_title_blocked"
    assert "Build the export step" not in _store_titles(df)
