"""test_add_goal_idempotent_replay.py — regression for  outcomes 2 and 1.

A caller that dies mid-call and re-sends the SAME add-goal request must get the goal the
first call filed, not a second one. The duplication gate cannot promise that: it runs
outside the file lock and the daemon is threaded, so two identical requests in flight can
both pass it and both write (guard-5739, guard-7167), and a re-send under an override files
the twin (rb-12060). The request body is the identity; identical requests run one at a time
and a success is replayed for _ADD_GOAL_REPLAY_TTL_S.

Contracts pinned:
  1. A second identical request after a success replays the first goal and files nothing.
  2. Two identical requests in flight at once file ONE goal (both events released by a
     barrier into one uninterrupted turn, guard-1829).
  3. NEGATIVE CONTROL: the same harness with the replay key disabled files TWO, so the
     harness really does reproduce the race the layer closes.
  4. Different bodies are not merged.
  5. A refused request is not remembered (the same refusal comes back, never a replay).
  6. The replay expires with the TTL.
  7. (outcome 1) A filing logs ONE stderr timing line naming every phase, so the access
     log's single duration_ms can be split into gate / lock / read / snapshot / write /
     changelog / unlock / verify / audit; a request refused before the pipeline logs none.
     The line ends with cpu (the request thread's CPU seconds) and load1 (the host's
     1-minute load average, "na" where the platform has none), so a call slow because the
     box was starved can be told from one that waited on the lock.
  8. The timing line is telemetry: a malformed call to it prints nothing and raises nothing.

Pattern: DaemonFixture + direct HTTP POST, mirroring test_add_goal_id_uniqueness_guard.py.
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
sys.path.insert(0, str(CORE_SCRIPTS))

from _daemon_fixture import DaemonFixture  # noqa: E402

from mind_api.src.endpoints import aspirations_write as aw  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_replay_registry():
    aw._add_goal_replay.clear()
    aw._add_goal_key_locks.clear()
    yield
    aw._add_goal_replay.clear()
    aw._add_goal_key_locks.clear()


def _make_world(tmp: Path) -> Path:
    world = tmp / "world"
    world.mkdir()
    seed = {
        "id": "g-100-01", "title": "Seed goal", "description": "Pre-existing goal",
        "status": "completed", "priority": "MEDIUM", "blocked_by": [],
        "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
        "origin_signal": "user_directive", "participants": ["agent"],
    }
    asp = {"id": "asp-100", "title": "replay regression", "motivation": "idempotent add-goal",
           "scope": "project", "priority": "MEDIUM", "status": "active",
           "created": "2026-05-01T00:00:00", "goals": [seed]}
    (world / "aspirations.jsonl").write_text(json.dumps(asp) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    agent_dir = tmp / "alpha"
    (agent_dir / "session").mkdir(parents=True)
    (agent_dir / "aspirations.jsonl").write_text("", encoding="utf-8")
    (agent_dir / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return world


def _body(title: str, **extra) -> dict:
    out = {
        "title": title, "description": "idempotent replay probe", "priority": "MEDIUM",
        "status": "pending", "blocked_by": [],
        "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
        "origin_signal": "investigate:replay-probe", "participants": ["agent"],
    }
    out.update(extra)
    return out


def _post(port: int, body: dict) -> tuple[int, dict]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/aspirations/add-goal?asp_id=asp-100&source=world",
        data=json.dumps(body).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", "alpha")
    req.add_header("X-Mind-Override-All", "test-fixture")
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def _titled(world: Path, title: str) -> list[dict]:
    asp = json.loads((world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines()[0])
    return [g for g in asp["goals"] if g.get("title") == title]


def _slow_pipeline(monkeypatch, seconds: float):
    """Keep the real gates; hold each request after them and before the lock, which is the
    window two identical in-flight requests share."""
    orig = aw._run_add_goal_pipeline

    def slow(ctx, goal, source, **kwargs):
        # Keywords pass through: the caller sends asp_id, and a stub that pins the old
        # signature turns every filing into a 500 (guard-2385).
        out = orig(ctx, goal, source, **kwargs)
        time.sleep(seconds)
        return out

    monkeypatch.setattr(aw, "_run_add_goal_pipeline", slow)


def _race(port: int, body: dict) -> list[tuple[int, dict]]:
    gate = threading.Barrier(2)
    results: list = [None, None]

    def go(i):
        gate.wait()
        results[i] = _post(port, body)

    threads = [threading.Thread(target=go, args=(i,)) for i in (0, 1)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=90)
    return results


def test_second_identical_request_replays_the_first_goal():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd))
        with DaemonFixture(world) as df:
            s1, first = _post(df.port, _body("Replay sequential"))
            s2, second = _post(df.port, _body("Replay sequential"))
            assert (s1, s2) == (200, 200), (first, second)
            assert second["goal_id"] == first["goal_id"]
            assert "idempotent_replay" not in first and second["idempotent_replay"] is True
            assert any("IDEMPOTENT REPLAY" in w for w in second["warnings"])
            assert len(_titled(world, "Replay sequential")) == 1


def test_two_identical_requests_in_flight_file_one_goal(monkeypatch):
    _slow_pipeline(monkeypatch, 0.6)
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd))
        with DaemonFixture(world) as df:
            (s1, r1), (s2, r2) = _race(df.port, _body("Replay concurrent"))
            assert (s1, s2) == (200, 200), (r1, r2)
            assert r1["goal_id"] == r2["goal_id"]
            assert sorted(bool(r.get("idempotent_replay")) for r in (r1, r2)) == [False, True]
            assert len(_titled(world, "Replay concurrent")) == 1


def test_negative_control_without_the_layer_the_race_files_two(monkeypatch):
    """The weaker variant, shipped on purpose: with the replay key disabled the SAME harness
    must file two goals, or test 2 proves nothing about the layer (guard-1829)."""
    _slow_pipeline(monkeypatch, 0.6)
    monkeypatch.setattr(aw, "_add_goal_replay_key", lambda ctx: None)
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd))
        with DaemonFixture(world) as df:
            (s1, r1), (s2, r2) = _race(df.port, _body("Replay control"))
            assert (s1, s2) == (200, 200), (r1, r2)
            assert r1["goal_id"] != r2["goal_id"]
            assert len(_titled(world, "Replay control")) == 2


def test_different_bodies_are_not_merged():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd))
        with DaemonFixture(world) as df:
            _, a = _post(df.port, _body("Replay distinct A"))
            _, b = _post(df.port, _body("Replay distinct B"))
            assert a["goal_id"] != b["goal_id"]
            assert "idempotent_replay" not in a and "idempotent_replay" not in b


def test_a_refused_request_is_not_remembered():
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd))
        with DaemonFixture(world) as df:
            bad = _body("Replay refused")
            bad["verification"] = "not an object"  # refused at the shape check, before any gate
            s1, r1 = _post(df.port, bad)
            s2, r2 = _post(df.port, bad)
            assert s1 == 400 and s2 == 400, (r1, r2)
            assert "idempotent_replay" not in r2
            assert _titled(world, "Replay refused") == []
            s3, r3 = _post(df.port, _body("Replay refused"))
            assert s3 == 200 and len(_titled(world, "Replay refused")) == 1


def test_the_replay_expires_with_the_ttl(monkeypatch):
    monkeypatch.setattr(aw, "_ADD_GOAL_REPLAY_TTL_S", 0)
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd))
        with DaemonFixture(world) as df:
            _, a = _post(df.port, _body("Replay expired"))
            time.sleep(0.05)
            _, b = _post(df.port, _body("Replay expired"))
            assert a["goal_id"] != b["goal_id"] and "idempotent_replay" not in b
            assert len(_titled(world, "Replay expired")) == 2


_PHASES = ("gate", "lock", "read", "snapshot", "write", "changelog", "unlock", "verify", "audit")
_TIMING = re.compile(
    r"\[daemon add_goal\] timing status=200 asp=asp-100 goal=(?P<goal>\S+) "
    r"total=(?P<total>[\d.]+)s " + " ".join(rf"{p}=(?P<{p}>[\d.]+)" for p in _PHASES)
    + r" cpu=(?P<cpu>[\d.]+) load1=(?P<load1>[\d.]+|na)$")


def _timing_lines(captured_err: str) -> list[str]:
    return [ln for ln in captured_err.splitlines() if "[daemon add_goal] timing" in ln]


def test_a_filing_logs_one_timing_line_naming_every_phase(capsys):
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd))
        with DaemonFixture(world) as df:
            s, filed = _post(df.port, _body("Timing probe"))
            assert s == 200, filed
    lines = _timing_lines(capsys.readouterr().err)
    assert len(lines) == 1, lines
    m = _TIMING.search(lines[0])
    assert m, lines[0]
    assert m["goal"] == filed["goal_id"]
    phases = [float(m[p]) for p in _PHASES]
    assert all(v >= 0 for v in phases), lines[0]
    # each value is rounded to 0.01 on its own, so the sum may exceed the total by < 10 * 0.005
    assert float(m["total"]) + 0.06 >= sum(phases), lines[0]
    # one thread cannot burn more CPU than the wall time it ran for (0.05 s of clock slop)
    assert 0 <= float(m["cpu"]) <= float(m["total"]) + 0.05, lines[0]
    assert (m["load1"] != "na") == hasattr(os, "getloadavg"), lines[0]


@pytest.mark.parametrize("mode,expected", [("value", "3.50"), ("missing", "na"), ("oserror", "na")])
def test_the_timing_line_carries_the_host_load_or_says_na(monkeypatch, capsys, mode, expected):
    """load1 is the 1-minute host load, and a platform without one still logs EVERY phase:
    the line ends "load1=na", so a line without the field can only come from an old build."""
    def _refuse():
        raise OSError("no load average here")

    if mode == "value":
        monkeypatch.setattr(os, "getloadavg", lambda: (3.5, 2.0, 1.0), raising=False)
    elif mode == "missing":
        monkeypatch.delattr(os, "getloadavg", raising=False)
    else:
        monkeypatch.setattr(os, "getloadavg", _refuse, raising=False)
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd))
        with DaemonFixture(world) as df:
            s, filed = _post(df.port, _body(f"Timing load {mode}"))
            assert s == 200, filed
    lines = _timing_lines(capsys.readouterr().err)
    assert len(lines) == 1, lines
    m = _TIMING.search(lines[0])
    assert m and m["load1"] == expected, lines[0]


def test_cpu_is_the_threads_cpu_time_and_not_the_wall_time(monkeypatch, capsys):
    """A call that sat idle for a second must read a total of a second and a cpu far below it:
    that gap is how a call waiting on the lock or the store is told from one starved of CPU."""
    _slow_pipeline(monkeypatch, 1.0)
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd))
        with DaemonFixture(world) as df:
            s, filed = _post(df.port, _body("Timing idle second"))
            assert s == 200, filed
    lines = _timing_lines(capsys.readouterr().err)
    assert len(lines) == 1, lines
    m = _TIMING.search(lines[0])
    assert m, lines[0]
    assert float(m["total"]) >= 1.0 and float(m["cpu"]) < float(m["total"]) - 0.5, lines[0]


def test_a_request_refused_before_the_pipeline_logs_no_timing_line(capsys):
    with tempfile.TemporaryDirectory() as tmpd:
        world = _make_world(Path(tmpd))
        with DaemonFixture(world) as df:
            bad = _body("Timing refused")
            bad["verification"] = "not an object"  # refused at the shape check, before any gate
            s, r = _post(df.port, bad)
            assert s == 400, r
    assert _timing_lines(capsys.readouterr().err) == []


def test_the_timing_line_swallows_what_it_cannot_format(capsys):
    class _Resp:
        status = 200
        body = b"not json"

    class _Ctx:
        query = {"asp_id": "asp-100"}

    aw._log_add_goal_timing(_Ctx(), [("start", 1.0)], _Resp(), 0.0)  # one mark: no phase to report
    aw._log_add_goal_timing(_Ctx(), [("start", 1.0), ("gate", 2.5)], _Resp(), 0.0)  # 200 body unreadable
    aw._log_add_goal_timing(None, [("start", 1.0), ("gate", 2.5)], None, 0.0)  # nothing usable at all
    assert _timing_lines(capsys.readouterr().err) == []
