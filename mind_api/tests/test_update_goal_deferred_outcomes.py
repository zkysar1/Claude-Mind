"""The deferred-outcomes gate on the daemon's update_goal (): the LIVE write path.

The wrappers are daemon-only, so this is the path every close and every field write takes.
core/scripts/tests/test_deferred_outcomes_close_paths.py pins the CLI mirror; the gate's own
logic is pinned in core/tests/gates/test_deferred_outcomes_gate.py. This file pins that the
daemon CALLS the gate on the completed transition, honors its verdict as a 400 with the gate's
output, leaves the record untouched on a refusal, and checks the field on write.

The uncommitted-work and completion-artifact gates run before the deferred-outcomes gate on the
completed path and inspect the real repo, so they are forced to pass here and the gate under
test runs for real (the same device the residual-work tests use).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
UPDATE_WRAPPER = REPO_ROOT / "core" / "scripts" / "aspirations-update-goal.sh"
GID = "g-001-50"


def _post(port: int, path: str, query: dict, body: bytes, *, agent: str = "alpha", timeout: float = 5):
    qs = urllib.parse.urlencode(query)
    url = f"http://127.0.0.1:{port}{path}?{qs}" if qs else f"http://127.0.0.1:{port}{path}"
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", agent)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _update_goal(port, field, value):
    return _post(port, "/v1/aspirations/update-goal", {"id": GID, "field": field, "source": "world"},
                 json.dumps(value).encode("utf-8"))


def _seed_goal(port):
    code, _ = _post(port, "/v1/aspirations/add-goal", {"asp_id": "asp-001", "source": "world"},
                    json.dumps({"id": GID, "title": "Carrier", "status": "pending",
                                "origin_signal": "user_directive"}).encode("utf-8"))
    assert code == 200


def _entry(**over):
    e = {"from_goal": "g-377-07", "outcome_index": 2, "text": "the live run reads the withhold line",
         "deferred_at": "2026-09-26T15:17:31", "deferred_by": "alpha"}
    e.update(over)
    return e


MET = {"disposition": "met", "evidence": "87/537 = 16.2 %. Source: msg-20260930-040549"}


@pytest.fixture
def aspirations_write_module():
    from mind_api.src.endpoints import aspirations_write
    return aspirations_write


@pytest.fixture
def carrier(running_daemon, aspirations_write_module, monkeypatch):
    """A pending goal on a daemon whose two earlier completion gates are forced to pass."""
    monkeypatch.setattr(aspirations_write_module, "_uncommitted_work_eval",
                        lambda **kw: {"would_block": False, "dirty_framework_files": []})
    monkeypatch.setattr(aspirations_write_module, "_completion_artifact_eval",
                        lambda **kw: {"would_block": False, "missing_artifacts": [], "near_misses": {},
                                      "checked_paths": 0, "goal_id": kw.get("goal_id"),
                                      "override_applied": None, "skipped_reason": None})
    project_root, port = running_daemon
    _seed_goal(port)
    return project_root, port


def _stored(project_root) -> dict:
    live = project_root / "world" / "aspirations.jsonl"
    for line in live.read_text(encoding="utf-8").splitlines():
        if line.strip():
            for g in json.loads(line).get("goals", []):
                if g.get("id") == GID:
                    return g
    raise AssertionError("goal not in the tmp world")


def test_an_unaddressed_entry_refuses_the_close_and_leaves_the_record_alone(carrier):
    project_root, port = carrier
    code, _ = _update_goal(port, "deferred_outcomes", [_entry()])
    assert code == 200
    code, body = _update_goal(port, "status", "completed")
    assert code == 400, body
    err = json.loads(body)
    assert err["error"] == "deferred_outcomes_unaddressed" and err["gate"] == "deferred-outcomes-gate"
    assert err["gate_output"]["would_block"] is True
    assert err["gate_output"]["unaddressed"][0]["reason"] == "no disposition yet"
    assert GID in err["detail"] and "aspirations-update-goal.sh" in err["detail"]
    stored = _stored(project_root)
    assert stored["status"] == "pending", "a refusal must not change the record"
    assert stored["deferred_outcomes"] == [_entry()]


def test_the_close_passes_once_the_entry_has_its_disposition(carrier):
    project_root, port = carrier
    assert _update_goal(port, "deferred_outcomes", [_entry()])[0] == 200
    assert _update_goal(port, "status", "completed")[0] == 400
    assert _update_goal(port, "deferred_outcomes", [_entry(**MET)])[0] == 200
    code, body = _update_goal(port, "status", "completed")
    assert code == 200, body
    assert _stored(project_root)["status"] == "completed"


def test_a_goal_with_nothing_deferred_to_it_closes_as_before(carrier):
    project_root, port = carrier  # the control: the same goal, no field
    code, body = _update_goal(port, "status", "completed")
    assert code == 200, body
    assert _stored(project_root)["status"] == "completed"


def test_the_gate_does_not_fire_for_a_transition_that_is_not_a_close(carrier, aspirations_write_module,
                                                                    monkeypatch):
    _, port = carrier
    assert _update_goal(port, "deferred_outcomes", [_entry()])[0] == 200
    calls = {"n": 0}
    real = aspirations_write_module._deferred_outcomes_eval

    def _spy(goal):
        calls["n"] += 1
        return real(goal)

    monkeypatch.setattr(aspirations_write_module, "_deferred_outcomes_eval", _spy)
    assert _update_goal(port, "status", "in-progress")[0] == 200
    assert calls["n"] == 0, "the completion gate must not run on an in-progress write"
    assert _update_goal(port, "status", "completed")[0] == 400
    assert calls["n"] == 1  # control: it runs on the close


def test_a_malformed_entry_is_refused_on_write_and_nothing_lands(carrier):
    project_root, port = carrier
    code, body = _update_goal(port, "deferred_outcomes", [_entry(dispostion="met")])
    assert code == 400, body
    err = json.loads(body)
    assert err["error"] == "deferred_outcomes_invalid" and err["gate"] == "deferred-outcomes-gate"
    assert "dispostion" in err["problems"][0]
    assert "deferred_outcomes" not in _stored(project_root)
    assert _update_goal(port, "deferred_outcomes", [_entry()])[0] == 200  # control: spelled right


def test_a_non_list_is_refused_on_write(carrier):
    _, port = carrier
    code, body = _update_goal(port, "deferred_outcomes", "see the progress note")
    assert code == 400 and json.loads(body)["error"] == "deferred_outcomes_invalid"


def test_a_list_that_drops_an_entry_is_refused_on_write(carrier):
    project_root, port = carrier
    keep, drop = _entry(), _entry(from_goal="g-377-12", outcome_index=1)
    assert _update_goal(port, "deferred_outcomes", [keep, drop])[0] == 200
    code, body = _update_goal(port, "deferred_outcomes", [keep])
    assert code == 400 and "never removed" in json.loads(body)["problems"][0]
    assert _stored(project_root)["deferred_outcomes"] == [keep, drop]
    code, _ = _update_goal(port, "deferred_outcomes", [keep, drop, _entry(from_goal="g-377-15")])
    assert code == 200  # control: appending keeps every entry


def test_the_field_is_known_to_the_unknown_field_gate(carrier):
    _, port = carrier
    code, body = _update_goal(port, "deferred_outcomes", [_entry()])
    assert code == 200 and "unknown_goal_field" not in body


def _wrapper(project_root, *args):
    """The real aspirations-update-goal.sh, which iteration-close do_verify runs to flip a goal to
    completed. RT_DIR points it at the fixture daemon (the device test_wrapper_aspirations_update_goal.py uses)."""
    env = os.environ.copy()
    env.update({"MIND_AGENT": "alpha", "MSYS_NO_PATHCONV": "1",
                "RT_DIR": str(project_root / "mind_api" / "state")})
    proc = subprocess.run([shutil.which("bash") or "bash", UPDATE_WRAPPER.as_posix(), *args],
                          env=env, capture_output=True, text=True, check=False)
    return proc.returncode, proc.stdout + proc.stderr


def test_the_close_writer_exits_nonzero_on_the_refusal_and_zero_once_answered(carrier):
    project_root, port = carrier
    assert _update_goal(port, "deferred_outcomes", [_entry()])[0] == 200
    rc, out = _wrapper(project_root, GID, "status", "completed")
    assert rc != 0, out  # do_verify runs this bare under set -e, so a 0 here would read as a close
    assert "deferred_outcomes_unaddressed" in out, out
    assert _stored(project_root)["status"] == "pending"
    assert _update_goal(port, "deferred_outcomes", [_entry(**MET)])[0] == 200  # control: the same goal, answered
    rc, out = _wrapper(project_root, GID, "status", "completed")
    assert rc == 0, out
    assert _stored(project_root)["status"] == "completed"
