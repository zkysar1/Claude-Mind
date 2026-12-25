"""The delivery gate through the CLI door of update-goal ().

The daemon is the live path and is pinned in mind_api/tests/test_delivery_gate_in_daemon_close.py.
core/scripts/aspirations.py cmd_update_goal is its documented twin (guard-547, guard-2323: a fix
wired into one door is inert on the other), so the sha companion on a status write is pinned here
through the real argparse entry point: a close that carries an unlanded sha keeps the dependent
blocked and registers the sha, the same close with none releases it, and a companion the twin
cannot carry is refused with nothing written.

The CLI probes the checkout it is run in, so each case runs inside a throwaway git repository whose
origin/main holds one commit and whose HEAD holds the unit's own, never pushed.

WHICH SABOTAGE REDDENS WHICH CASE (guard-2435). Measured 2026-12-12 on a scratch copy of the tree with
core/scripts/mutation-partition-proof.sh (restore byte-verified after every mutant). Cases are named by
a substring of their test name.

  sabotage                                                red cases
  twin never applies the companion sha                    a_close_that_registers_an_unlanded_sha_keeps_the_dependent_blocked
  twin: no stranding verdict holds                        a_close_that_registers_an_unlanded_sha_keeps_the_dependent_blocked
  twin: sha shape unchecked                               a_sha_companion_the_twin_cannot_carry[value0], [value1]
  twin: placement unchecked (status completed)            a_sha_companion_the_twin_cannot_carry[value2]
  gate: a blocker with no sha holds                       the_same_close_with_no_sha_releases_the_dependent

Run: STORAGE_BACKEND=local py -3 -m pytest core/scripts/tests/test_delivery_gate_cli_door.py -q
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
CLI_FILE = PROJECT_ROOT / "core" / "scripts" / "aspirations.py"

BLOCKER = "g-101-01"
DEP = "g-101-02"


def _git(root, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=root,
                          check=True, capture_output=True, text=True, timeout=60).stdout.strip()


def _goal(gid, **extra):
    g = {
        "id": gid, "title": f"Goal {gid}", "description": "delivery gate CLI-door fixture",
        "status": "pending", "priority": "MEDIUM", "blocked_by": [],
        "verification": {"outcomes": ["x"], "checks": [], "preconditions": []},
        "origin_signal": "user_directive", "participants": ["agent"],
    }
    g.update(extra)
    return g


@pytest.fixture
def box(tmp_path):
    """A tmp world (blocker open, dependent blocked on it) and a git checkout whose HEAD is the
    blocker's own commit, never pushed. -> (world dir, checkout dir, the unit's sha)."""
    world = tmp_path / "world"
    world.mkdir()
    asp = {"id": "asp-101", "title": "Delivery gate CLI door", "status": "active", "priority": "LOW",
           "goals": [_goal(BLOCKER, status="in-progress"),
                     _goal(DEP, status="blocked", blocked_by=[BLOCKER],
                           blocked_since="2026-12-01T00:00:00")],
           "progress": {"completed_goals": 0, "total_goals": 2}}
    (world / "aspirations.jsonl").write_text(json.dumps(asp) + "\n", encoding="utf-8")
    repo = tmp_path / "checkout"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "init")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "commit", "-q", "--allow-empty", "-m", f"fix({BLOCKER}): the unit's own change")
    return world, repo, _git(repo, "rev-parse", "HEAD")


def _stored(world, gid):
    for line in (world / "aspirations.jsonl").read_text(encoding="utf-8").splitlines():
        if line.strip():
            for g in json.loads(line).get("goals", []):
                if g.get("id") == gid:
                    return g
    raise AssertionError(f"{gid} is not in the tmp world")


def _update(box, value):
    """The real argparse entry point, run inside the checkout. STORAGE_BACKEND=local keeps a tmp
    write off the production store (guard-955); --override-uncommitted is the one gate that reads
    the REAL working tree, so it is the one a completed close needs (see test_completed_by_sid_stamp)."""
    world, repo, _sha = box
    env = os.environ.copy()
    env.update({"STORAGE_BACKEND": "local", "MIND_WORLD": str(world),
                "MIND_META": str(world.parent / "meta"), "MIND_AGENT": "delta",
                "MIND_OVERRIDE_ALL": "test-fixture"})
    env.pop("MIND_SID", None)
    return subprocess.run(
        [sys.executable, str(CLI_FILE), "--source", "world", "update-goal", BLOCKER, "status",
         value, "--override-uncommitted", "hermetic delivery gate fixture"],
        cwd=str(repo), env=env, capture_output=True, text=True, timeout=180)


def test_a_close_that_registers_an_unlanded_sha_keeps_the_dependent_blocked(box):
    world, _repo, sha = box
    proc = _update(box, json.dumps({"value": "completed", "commit_sha": sha}))
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0, out
    assert f"delivery-hold: {DEP} keeps blocked_by {BLOCKER}" in out, out
    blocker = _stored(world, BLOCKER)
    assert blocker["status"] == "completed" and blocker["commit_sha"] == sha, blocker
    dep = _stored(world, DEP)
    assert dep["blocked_by"] == [BLOCKER] and dep["status"] == "blocked", dep


def test_the_same_close_with_no_sha_releases_the_dependent(box):
    world, _repo, _sha = box
    proc = _update(box, "completed")
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0, out
    assert "delivery-hold" not in out, out
    assert "commit_sha" not in _stored(world, BLOCKER)
    dep = _stored(world, DEP)
    assert dep["blocked_by"] == [] and dep["status"] == "pending", dep


@pytest.mark.parametrize("value", [
    {"value": "completed", "commit_sha": "zzzzzzz"},
    {"value": "completed", "commit_sha": "abcdef"},
    {"value": "skipped", "commit_sha": "0123456789abcdef0123456789abcdef01234567"},
])
def test_a_sha_companion_the_twin_cannot_carry_is_refused_and_writes_nothing(box, value):
    world, _repo, _sha = box
    proc = _update(box, json.dumps(value))
    assert proc.returncode == 1, proc.stdout + proc.stderr
    blocker = _stored(world, BLOCKER)
    assert blocker["status"] == "in-progress" and "commit_sha" not in blocker, blocker
    assert _stored(world, DEP)["blocked_by"] == [BLOCKER]
