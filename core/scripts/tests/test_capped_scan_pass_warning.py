"""test_capped_scan_pass_warning.py — regression tests for .

THE DEFECT: the uncommitted-work gate's cross-repo scan is capped
(SCAN_BUDGET_S, g-115-14780) and a capped scan names what it did not probe
(`scan_incomplete`). A REFUSAL carries that caveat in its verdict. But a
close that PASSES under a capped scan was silent to its caller: the only
trace was a WARN on the daemon's stderr, because _run_update_goal_gates
(mind_api/src/endpoints/aspirations_write.py) dropped unc_result on the
pass path. A pass on a partial census read as a pass on the whole census.

THE CONTRACT PINNED HERE (the goal's two verification outcomes):
  1. A status write that completes under a capped scan returns 200 with a
     `warnings` entry naming `scan_incomplete` AND the unprobed checkout
     count. These tests fail on the old behaviour (the pass path drops
     unc_result) and pass on the new.
  2. The warnings entry is a plain list of strings — the shape the existing
     callers (aspirations-update-goal.sh re-emits resp["warnings"] to
     stderr; the close wrappers do the same) already consume, so surfacing
     it changes no exit code.

Hermetic: the per-checkout probe is stubbed with a sleep and the delivery
roots are injected, so no repository is read and the timing is the test's
own. The budget cap is set by monkeypatching SCAN_BUDGET_S (read at call
time — pinned by test_uncommitted_work_scan_budget.py).
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "gates"))

import gates.uncommitted_work as uw  # noqa: E402
from _daemon_fixture import DaemonFixture  # noqa: E402

PROJECT_ROOT = SCRIPTS.parent.parent
AGENT = "alpha"
GOAL_ID = "g-115-15071"


def _goal(goal_id: str, status: str = "in-progress") -> dict:
    return {
        "id": goal_id,
        "title": f"capped-scan pass fixture {goal_id}",
        "description": "seeded by test_capped_scan_pass_warning (g-115-15071)",
        "status": status,
        "priority": "MEDIUM",
        "blocked_by": [],
        "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
        "origin_signal": "spark",
        "participants": ["agent"],
    }


def _make_world(tmp: Path, goal: dict) -> Path:
    world = tmp / "world"
    world.mkdir(parents=True, exist_ok=True)
    asp = {
        "id": "asp-115",
        "title": "capped-scan pass fixtures",
        "motivation": "g-115-15071 regression",
        "scope": "project",
        "priority": "MEDIUM",
        "status": "active",
        "created": "2026-12-18T00:00:00",
        "goals": [goal],
    }
    (world / "aspirations.jsonl").write_text(
        json.dumps(asp, ensure_ascii=False) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return world


def _daemon_update(port: int, goal_id: str, value: str,
                   headers: dict | None = None) -> tuple:
    url = (f"http://127.0.0.1:{port}/v1/aspirations/update-goal"
           f"?id={urllib.parse.quote(goal_id)}"
           f"&field={urllib.parse.quote('status')}"
           f"&source=world")
    data = json.dumps(value).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", AGENT)
    req.add_header("X-Mind-Override-All", "test-fixture")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8")
        try:
            return e.code, json.loads(body)
        except json.JSONDecodeError:
            return e.code, {"raw": body}


def _fake_roots(tmp_path: Path, n: int) -> list:
    out = []
    for i in range(n):
        d = tmp_path / f"product-{i:02d}"
        (d / ".git").mkdir(parents=True, exist_ok=True)
        out.append(d)
    return out


def _slow_probe(delay: float):
    """Stand-in for _check_one_repo: every checkout gets a non-blocking
    finding after `delay` seconds, so a tight budget cuts the census."""
    def _probe(repo, fresh_hours, goal_id="", world_dir=None, *a, **kw):
        time.sleep(delay)
        return {"repo": str(repo), "default_ref": "refs/remotes/origin/main",
                "dirty_tracked": [], "stale_dirty_tracked": [],
                "stranded_commits": [], "stale_stranded_commits": [],
                "unattributed_unmerged": [],
                "content_free_stranded_commits": [],
                "landed_stranded_commits": [], "landed_via": {},
                "refspec_complete": True}
    return _probe


def _scan_warnings(body: dict) -> list:
    return [w for w in (body.get("warnings") or [])
            if isinstance(w, str) and "scan_incomplete" in w]


def test_a_passing_close_under_a_capped_scan_names_scan_incomplete_and_the_unprobed_count(
        tmp_path, monkeypatch):
    """Outcome 1, the RED-on-old-code case: the scan is cut at its budget,
    the close PASSES, and the 200 must say the census was partial."""
    world = _make_world(tmp_path, _goal(GOAL_ID))
    roots = _fake_roots(tmp_path, 40)
    monkeypatch.setattr(uw, "_delivery_repo_roots", lambda wd: roots)
    monkeypatch.setattr(uw, "_check_one_repo", _slow_probe(0.2))
    # 0.2s per checkout x 40 = 8s unbounded; 0.5s cuts it after ~2.
    monkeypatch.setattr(uw, "SCAN_BUDGET_S", 0.5)
    with DaemonFixture(world) as df:
        status, body = _daemon_update(df.port, GOAL_ID, "completed")
    assert status == 200, body
    hits = _scan_warnings(body)
    assert hits, f"pass under a capped scan carried no scan_incomplete warning: {body.get('warnings')}"
    w = hits[0]
    # The entry names the unprobed checkout count (total minus probed).
    assert "unprobed" in w, w
    import re
    m = re.search(r"after (\d+) of (\d+) delivery checkouts", w)
    assert m, w
    probed, total = int(m.group(1)), int(m.group(2))
    assert total == 40 and 1 <= probed < 40, w
    unprobed = int(re.search(r"\((\d+) unprobed", w).group(1))
    assert unprobed == total - probed, w


def test_a_whole_census_pass_carries_no_scan_warning(tmp_path, monkeypatch):
    """Positive control: the same wiring with a budget it meets reports no
    cut — a box that was fine stays as it was."""
    world = _make_world(tmp_path, _goal(GOAL_ID))
    roots = _fake_roots(tmp_path, 3)
    monkeypatch.setattr(uw, "_delivery_repo_roots", lambda wd: roots)
    monkeypatch.setattr(uw, "_check_one_repo", _slow_probe(0.0))
    monkeypatch.setattr(uw, "SCAN_BUDGET_S", 30.0)
    with DaemonFixture(world) as df:
        status, body = _daemon_update(df.port, GOAL_ID, "completed")
    assert status == 200, body
    assert _scan_warnings(body) == [], body.get("warnings")


def test_the_warning_entry_is_a_plain_string_list_callers_already_consume(
        tmp_path, monkeypatch):
    """Outcome 2's shape half: warnings stays a list of strings, so
    aspirations-update-goal.sh's `for w in resp.get('warnings')` re-emission
    (and the close wrappers' identical loop) surface it with no exit-code
    change — the wrapper code itself is unchanged by this fix."""
    world = _make_world(tmp_path, _goal(GOAL_ID))
    roots = _fake_roots(tmp_path, 40)
    monkeypatch.setattr(uw, "_delivery_repo_roots", lambda wd: roots)
    monkeypatch.setattr(uw, "_check_one_repo", _slow_probe(0.2))
    monkeypatch.setattr(uw, "SCAN_BUDGET_S", 0.5)
    with DaemonFixture(world) as df:
        status, body = _daemon_update(df.port, GOAL_ID, "completed")
    assert status == 200, body
    warns = body.get("warnings")
    assert isinstance(warns, list), body
    for w in warns:
        assert isinstance(w, str), warns