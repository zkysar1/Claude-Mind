""" - the writes credential-defer-recheck.py uses to clear or re-stamp an
expired credentials-required blocker_ref are ACCEPTED by the real daemon and leave
the stored goal in the intended state.

core/scripts/tests/test_credential_blocker_expiry_reprobe.py stubs the daemon, so
it proves the sweep's decisions and write ORDER and nothing about whether the
daemon takes the writes. This file is that seam. It runs the sweep's own functions
through _rt against the isolated daemon of the running_daemon fixture (RT_PORT_FILE
points _rt at it), so a refusal, a payload the validator rewrites, or a status
cascade that undoes a write fails here and nowhere else.

Not covered, by design: the env-read probe and the board post. Both are stubbed so
a test can never post to the real board or read the real credential store; the
probe is exercised against the real parser by the core/scripts/tests file.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "core" / "scripts"
KEY = "SERVICE_API_KEY"
CREATED = "2026-01-01T00:00:00"
EXPIRED = "2026-01-06T00:00:00"


@pytest.fixture
def sweep(running_daemon, monkeypatch):
    """The sweep module with _rt aimed at the fixture's isolated daemon."""
    project_root, _port = running_daemon
    monkeypatch.setenv("RT_PORT_FILE", str(project_root / "mind_api" / "state" / "daemon.port"))
    monkeypatch.setenv("MIND_AGENT", "alpha")
    monkeypatch.delenv("MIND_SID", raising=False)
    monkeypatch.syspath_prepend(str(SCRIPTS))
    spec = importlib.util.spec_from_file_location(
        "cdr_for_daemon_write_test", SCRIPTS / "credential-defer-recheck.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _post(port, path, query, body):
    url = f"http://127.0.0.1:{port}{path}?{urllib.parse.urlencode(query)}"
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", "alpha")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _update(port, goal_id, field, value):
    code, body = _post(port, "/v1/aspirations/update-goal",
                       {"id": goal_id, "field": field, "source": "world"},
                       json.dumps(value).encode("utf-8"))
    assert code == 200, (field, body)


def _read_goal(project_root, goal_id):
    live = project_root / "world" / "aspirations.jsonl"
    for line in live.read_text(encoding="utf-8").splitlines():
        if line.strip():
            for g in json.loads(line).get("goals", []):
                if g.get("id") == goal_id:
                    return g
    return None


def _blocked_goal(port, project_root, *, type_="credentials-required", why=None, **ref_extra):
    """A goal blocked behind an EXPIRED ref, built the way a real blocker is: ref first, then status."""
    code, body = _post(port, "/v1/aspirations/add-goal", {"asp_id": "asp-001", "source": "world"},
                       json.dumps({"title": f"Seed goal for reprobe write test {uuid.uuid4().hex[:8]}",
                                   "status": "pending", "origin_signal": "user_directive",
                                   "description": "x" * 100}).encode("utf-8"))
    assert code == 200, body
    gid = json.loads(body)["goal"]["id"]
    ref = {"type": type_, "external_id": f"credential {KEY}", "created_at": CREATED,
           "expires_at": EXPIRED, **ref_extra}
    if why:
        ref["why"] = why
    _update(port, gid, "blocker_ref", ref)
    _update(port, gid, "status", "blocked")
    return gid


def test_the_daemon_keeps_the_expired_clock_it_is_given(running_daemon):
    """Premise of every case below: a supplied expires_at survives, so the goal IS expired in the store."""
    project_root, port = running_daemon
    stored = _read_goal(project_root, _blocked_goal(port, project_root))
    assert stored["status"] == "blocked"
    assert (stored["blocker_ref"]["created_at"], stored["blocker_ref"]["expires_at"]) == (CREATED, EXPIRED)


def test_clear_restores_pending_and_drops_the_ref_through_the_real_daemon(running_daemon, sweep):
    project_root, port = running_daemon
    gid = _blocked_goal(port, project_root)
    goal = _read_goal(project_root, gid)
    ok, note = sweep._clear_blocker("world", goal)
    after = _read_goal(project_root, gid)
    assert (ok, note) == (True, "status->pending, blocker_ref->null")
    assert after["status"] == "pending"
    assert after["blocker_ref"] is None
    assert after.get("blocked_since") == goal.get("blocked_since"), \
        "blocked_since is the stall clock: restoring a goal must not launder it"


def test_clear_through_the_daemon_leaves_a_goal_with_a_dependency_blocked(running_daemon, sweep):
    project_root, port = running_daemon
    gid = _blocked_goal(port, project_root)
    _update(port, gid, "blocked_by", ["g-001-1"])
    goal = _read_goal(project_root, gid)
    ok, note = sweep._clear_blocker("world", goal)
    after = _read_goal(project_root, gid)
    assert (ok, note) == (True, "blocker_ref->null")
    assert after["status"] == "blocked" and after["blocker_ref"] is None


def test_restamp_is_normalised_by_the_real_validator_and_no_longer_expired(running_daemon, sweep):
    project_root, port = running_daemon
    gid = _blocked_goal(port, project_root, why="every credential source was denied", state_hash="h1")
    goal = _read_goal(project_root, gid)
    ok, _note = sweep._restamp_ref("world", goal, goal["blocker_ref"], KEY, "env-read has returned false",
                                   "2026-11-24T22:00:00")
    after = _read_goal(project_root, gid)
    ref = after["blocker_ref"]
    assert ok and after["status"] == "blocked", "a still-denied goal stays blocked"
    assert ref["first_created_at"] == CREATED
    assert ref["why"].startswith("every credential source was denied [re-verified 2026-11-24T22:00:00")
    assert (ref["type"], ref["external_id"], ref["state_hash"]) == (
        "credentials-required", f"credential {KEY}", "h1")
    hours = (dt.datetime.fromisoformat(ref["expires_at"]) - dt.datetime.now()).total_seconds() / 3600
    assert 119.5 < hours < 120.5, "the daemon stamps the credentials-required TTL from its own table"
    assert dt.datetime.fromisoformat(ref["created_at"]) > dt.datetime.fromisoformat(CREATED)
    assert sweep._expired_credential_ref(after, dt.datetime.now()) is None


def test_a_second_restamp_replaces_the_note_and_keeps_the_first_assertion(running_daemon, sweep):
    project_root, port = running_daemon
    gid = _blocked_goal(port, project_root, why="denied")
    for stamp in ("2026-11-24T22:00:00", "2026-11-29T22:00:00"):
        goal = _read_goal(project_root, gid)
        ref = dict(goal["blocker_ref"], expires_at=EXPIRED)       # the clock has run out again
        ok, _ = sweep._restamp_ref("world", goal, ref, KEY, "d", stamp)
        assert ok
    ref = _read_goal(project_root, gid)["blocker_ref"]
    assert ref["why"].count("[re-verified") == 1 and "2026-11-29T22:00:00" in ref["why"]
    assert ref["first_created_at"] == CREATED


def test_a_refused_write_is_reported_by_the_sweep_not_raised(running_daemon, sweep):
    ghost = {"id": "g-999-999", "status": "blocked", "blocker_ref": {"type": "credentials-required"}}
    ok, note = sweep._clear_blocker("world", ghost)
    assert ok is False and "refused" in note
    ok2, note2 = sweep._restamp_ref("world", ghost, ghost["blocker_ref"], KEY, "d", "2026-11-24T22:00:00")
    assert ok2 is False and note2


def test_main_runs_the_whole_sweep_through_the_real_daemon(running_daemon, sweep, monkeypatch, capsys):
    """Read, probe verdict, write, and the post: one pass, real store, stubbed probe and board."""
    project_root, port = running_daemon
    clear_id = _blocked_goal(port, project_root)
    keep_id = _blocked_goal(port, project_root)
    posts = []
    monkeypatch.setattr(sweep, "_probe_env_key_state", lambda key: ("present", "d"))
    monkeypatch.setattr(sweep, "_post_board", lambda body, tags: posts.append(tags) or (True, "ok"))
    # keep_id's ref names no key, so it is unprobeable and must come out untouched.
    _update(port, keep_id, "blocker_ref", {"type": "credentials-required", "external_id": "svc:opaque",
                                           "created_at": CREATED, "expires_at": EXPIRED})
    monkeypatch.setattr(sys, "argv", ["credential-defer-recheck.py", "--apply", "--metrics-log", ""])
    sweep.main()
    out = json.loads(capsys.readouterr().out)
    assert (out["blockers_expired"], out["blockers_cleared"], out["blockers_unprobeable"]) == (2, 1, 1)
    assert out["blockers_write_failed"] == 0 and len(posts) == 1 and clear_id in posts[0]
    cleared = _read_goal(project_root, clear_id)
    assert cleared["status"] == "pending" and cleared["blocker_ref"] is None
    untouched = _read_goal(project_root, keep_id)
    assert untouched["status"] == "blocked"
    assert untouched["blocker_ref"]["expires_at"] == EXPIRED, "an unprobeable ref keeps today's clock"
