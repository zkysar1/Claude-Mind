""" on the LIVE path — the daemon cascade asks the delivery gate.

THE DEFECT. `core/scripts/aspirations.py::_clear_stale_blockers` asks
`_delivery_gate.held_blocker_ids` and keeps a dependent blocked while its
resolved blocker's recorded commit is definitively not reachable from
origin/main (only on a worker carrier ref). The daemon twin,
`mind_api/src/endpoints/aspirations_write.py::_clear_stale_blockers_inline`,
never asked it, and the daemon copy is the one that runs:
aspirations-update-goal.sh is daemon-only, and every close (update_goal's
terminal-status branch, complete, complete_intent, complete_by, retire,
archive_sweep) runs the daemon cascade. So a blocker closed before its work
landed released its dependents at once. core/scripts/tests/
test_delivery_gated_unblock.py pins only the CLI copy.

THE SEAM is the same as the CLI test's: `_delivery_gate._load_prober` is
swapped for a stub with commit-reachability.py's `triage` contract, so the
real release path runs with only the git boundary replaced. The fail-open
cases (no sha, landed) must still release.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path

import pytest


class _StubProber:
    """Same `triage` contract as commit-reachability.py, no git."""

    def __init__(self, verdict, reason="stub"):
        self.verdict = verdict
        self.reason = reason
        self.calls = []

    def triage(self, repo, sha, target_ref="origin/main", **kw):
        # The daemon asks with do_fetch=False (it holds the goal store's write lock); the real prober takes that option.
        self.calls.append((repo, sha, target_ref))
        return {"verdict": self.verdict, "reason": self.reason,
                "landed": self.verdict == "LANDED"}


@pytest.fixture
def aw():
    from mind_api.src.endpoints import aspirations_write
    return aspirations_write


@pytest.fixture
def stub_prober(monkeypatch, aw):
    """Install a stub prober at the gate's seam; returns a setter."""
    import _delivery_gate

    def _install(prober):
        monkeypatch.setattr(_delivery_gate, "_load_prober",
                            lambda script_dir=None: prober)
        return prober
    return _install


def _items(blocker_extra=None):
    blocker = {"id": "g-blk", "status": "completed"}
    blocker.update(blocker_extra or {})
    return [{"id": "asp-t", "goals": [
        blocker,
        {"id": "g-dep", "status": "blocked", "blocked_by": ["g-blk"],
         "blocked_since": "2026-09-04T00:00:00"},
    ]}]


def _dep(items):
    return [g for g in items[0]["goals"] if g["id"] == "g-dep"][0]


def test_worker_ref_blocker_does_not_release_dependent(aw, stub_prober):
    stub = stub_prober(_StubProber("STRANDED_WORKER_REF",
                                   "only on refs/workers/alpha/<sid>"))
    items = _items({"commit_sha": "c0cb93130"})
    aw._clear_stale_blockers_inline(items, {"g-blk"}, repo=Path("/repo"))
    dep = _dep(items)
    assert dep["blocked_by"] == ["g-blk"], (
        "daemon cascade released a dependent while its blocker's deliverable "
        "existed only on a worker carrier ref")
    assert dep["status"] == "blocked"
    assert dep["blocked_since"] is not None
    assert stub.calls and Path(stub.calls[0][0]) == Path("/repo")


def test_dependent_released_once_commit_is_reachable(aw, stub_prober):
    stub_prober(_StubProber("LANDED"))
    items = _items({"commit_sha": "c0cb93130"})
    aw._clear_stale_blockers_inline(items, {"g-blk"}, repo=Path("/repo"))
    dep = _dep(items)
    assert dep["blocked_by"] == []
    assert dep["status"] == "pending"


def test_blocker_without_sha_still_releases(aw, stub_prober):
    stub_prober(_StubProber("STRANDED_WORKER_REF"))
    items = _items()
    aw._clear_stale_blockers_inline(items, {"g-blk"}, repo=Path("/repo"))
    assert _dep(items)["blocked_by"] == []


def test_prober_failure_releases(aw, monkeypatch):
    import _delivery_gate

    def boom(*a, **k):
        raise RuntimeError("gate exploded")
    monkeypatch.setattr(_delivery_gate, "held_blocker_ids", boom)
    items = _items({"commit_sha": "c0cb93130"})
    aw._clear_stale_blockers_inline(items, {"g-blk"}, repo=Path("/repo"))
    assert _dep(items)["blocked_by"] == []


def _write_world(world: Path) -> None:
    asp = {
        "id": "asp-001", "title": "delivery gate fixture",
        "motivation": "Pin the daemon delivery gate", "scope": "project",
        "priority": "MEDIUM", "status": "active",
        "created": "2026-11-01T00:00:00",
        "goals": [
            {"id": "g-001-01", "title": "the blocker", "status": "pending",
             "priority": "MEDIUM", "blocked_by": [], "description": "x" * 100,
             "commit_sha": "c0cb93130", "origin_signal": "user_directive",
             "participants": ["agent"],
             "verification": {"outcomes": ["x"], "checks": [],
                              "preconditions": []}},
            {"id": "g-001-02", "title": "the dependent", "status": "blocked",
             "priority": "MEDIUM", "blocked_by": ["g-001-01"],
             "blocked_since": "2026-11-01T00:00:00", "description": "x" * 100,
             "origin_signal": "user_directive", "participants": ["agent"],
             "verification": {"outcomes": ["x"], "checks": [],
                              "preconditions": []}},
        ],
    }
    (world / "aspirations.jsonl").write_text(
        json.dumps(asp, ensure_ascii=True) + "\n", encoding="utf-8")


def _close(port: int, goal_id: str) -> tuple:
    url = (f"http://127.0.0.1:{port}/v1/aspirations/update-goal"
           f"?id={goal_id}&field=status&source=world")
    req = urllib.request.Request(url, data=json.dumps("completed").encode(),
                                 method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Mind-Agent", "alpha")
    req.add_header("X-Mind-Override-All", "test-fixture")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def _goal(world: Path, goal_id: str) -> dict:
    for line in (world / "aspirations.jsonl").read_text(
            encoding="utf-8").splitlines():
        if line.strip():
            for g in json.loads(line).get("goals", []):
                if g.get("id") == goal_id:
                    return g
    raise AssertionError(f"{goal_id} missing")


def test_update_goal_close_holds_dependent_of_stranded_blocker(
        running_daemon, stub_prober):
    """End to end through the update-goal endpoint every
    aspirations-update-goal.sh close reaches."""
    project_root, port = running_daemon
    world = project_root / "world"
    _write_world(world)
    stub = stub_prober(_StubProber("STRANDED_WORKER_REF"))

    status, body = _close(port, "g-001-01")
    assert status == 200, body
    assert _goal(world, "g-001-01")["status"] == "completed"
    dep = _goal(world, "g-001-02")
    assert dep["blocked_by"] == ["g-001-01"], (
        "update-goal close released the dependent of a stranded blocker")
    assert dep["status"] == "blocked"
    assert stub.calls and Path(stub.calls[0][0]) == Path(project_root)


def test_update_goal_close_releases_dependent_of_landed_blocker(
        running_daemon, stub_prober):
    project_root, port = running_daemon
    world = project_root / "world"
    _write_world(world)
    stub_prober(_StubProber("LANDED"))

    status, body = _close(port, "g-001-01")
    assert status == 200, body
    dep = _goal(world, "g-001-02")
    assert dep["blocked_by"] == []
    assert dep["status"] == "pending"


# --- the blocker's aspiration left the live list (research desk, 2026-12-11) --
# complete, complete_intent, retire and archive_sweep pop the aspiration out of
# `items` before the cascade runs. The resolved blockers are its goals, so a
# lookup built from `items` alone never saw their commit_sha and the gate
# released every dependent. They now arrive in `archived`.

def _split_items(blocker_extra=None):
    blocker = {"id": "g-blk", "status": "completed"}
    blocker.update(blocker_extra or {})
    gone = {"id": "asp-gone", "goals": [blocker]}
    live = [{"id": "asp-live", "goals": [
        {"id": "g-dep", "status": "blocked", "blocked_by": ["g-blk"],
         "blocked_since": "2026-09-04T00:00:00"}]}]
    return gone, live


def test_archived_blocker_aspiration_still_holds_dependent(aw, stub_prober):
    stub = stub_prober(_StubProber("STRANDED_WORKER_REF"))
    gone, live = _split_items({"commit_sha": "c0cb93130"})
    aw._clear_stale_blockers_inline(live, {"g-blk"}, repo=Path("/repo"),
                                    archived=[gone])
    dep = _dep(live)
    assert dep["blocked_by"] == ["g-blk"], (
        "cascade released a dependent because its blocker's aspiration had "
        "already left the live list")
    assert dep["status"] == "blocked"
    assert stub.calls


def test_archived_blocker_aspiration_releases_once_landed(aw, stub_prober):
    stub_prober(_StubProber("LANDED"))
    gone, live = _split_items({"commit_sha": "c0cb93130"})
    aw._clear_stale_blockers_inline(live, {"g-blk"}, repo=Path("/repo"),
                                    archived=[gone])
    assert _dep(live)["blocked_by"] == []
    assert _dep(live)["status"] == "pending"


def _write_world_two_asps(world: Path) -> None:
    common = {"priority": "MEDIUM", "description": "x" * 100,
              "origin_signal": "user_directive", "participants": ["agent"],
              "verification": {"outcomes": ["x"], "checks": [],
                               "preconditions": []}}
    blk_asp = {
        "id": "asp-001", "title": "blocker home", "motivation": "m",
        "scope": "project", "priority": "MEDIUM", "status": "active",
        "created": "2026-11-01T00:00:00",
        "goals": [dict(common, id="g-001-01", title="the blocker",
                       status="completed", blocked_by=[],
                       commit_sha="c0cb93130")],
    }
    dep_asp = {
        "id": "asp-002", "title": "dependent home", "motivation": "m",
        "scope": "project", "priority": "MEDIUM", "status": "active",
        "created": "2026-11-01T00:00:00",
        "goals": [dict(common, id="g-002-01", title="the dependent",
                       status="blocked", blocked_by=["g-001-01"],
                       blocked_since="2026-11-01T00:00:00")],
    }
    (world / "aspirations.jsonl").write_text(
        "".join(json.dumps(a, ensure_ascii=True) + "\n"
                for a in (blk_asp, dep_asp)), encoding="utf-8")


def _post(port: int, path: str) -> tuple:
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=b"",
                                 method="POST")
    req.add_header("X-Mind-Agent", "alpha")
    req.add_header("X-Mind-Override-All", "test-fixture")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


@pytest.mark.parametrize("path", [
    "/v1/aspirations/retire?asp_id=asp-001&source=world",
    "/v1/aspirations/complete?asp_id=asp-001&source=world",
])
def test_archiving_blocker_aspiration_holds_dependent_end_to_end(
        running_daemon, stub_prober, path):
    project_root, port = running_daemon
    world = project_root / "world"
    _write_world_two_asps(world)
    stub = stub_prober(_StubProber("STRANDED_WORKER_REF"))

    status, body = _post(port, path)
    assert status == 200, body
    dep = _goal(world, "g-002-01")
    assert dep["blocked_by"] == ["g-001-01"], (
        f"{path.split('?')[0]} released the dependent of a stranded blocker")
    assert dep["status"] == "blocked"
    assert stub.calls
