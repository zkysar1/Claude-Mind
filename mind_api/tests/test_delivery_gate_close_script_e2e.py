"""A worker's close, end to end through the real close script ().

test_delivery_gate_in_daemon_close.py pins the daemon, the update-goal wrapper and the git verdicts.
test_close_stamps_one_write.py pins the close script's own regions one at a time. This file joins
them: the REAL iteration-close.sh runs a worker-role close, derives the unit's sha with the real
_delivery_gate.py, hands it to the REAL update-goal wrapper, which sends it to the in-process daemon
whose cascade decides what happens to the goal's dependent. Only the close script's other
collaborators are stubs (the set test_close_path_dependent_defer_read.py stages), and the staged tree
IS the daemon's project root, so the sha the close derives names a commit in the repository the
daemon probes.

  1. a worker close of a unit with an unlanded commit of its own keeps the dependent blocked, and the
     sha is on the closed goal;
  2. the same close by a reducer registers no sha and releases the dependent, as every close did
     before the gate existed (the control: only the role differs);
  3. a worker close of a unit that committed nothing, whose checkout HEAD is a local merge of another
     unit's work, registers no sha and releases the dependent (g-115-14750).

WHICH SABOTAGE REDDENS WHICH CASE (guard-2435). Measured 2026-12-12 on a scratch copy of the tree with
core/scripts/mutation-partition-proof.sh (restore byte-verified after every mutant). Cases are named by
a substring of their test name.

  sabotage                                                red cases
  daemon: companion sha never applied                     unlanded_commit_keeps_the_dependent_blocked
  wrapper: drops the sha before the request               unlanded_commit_keeps_the_dependent_blocked
  close script: `--commit-sha` left off the status write  unlanded_commit_keeps_the_dependent_blocked
  close script: `--commit-sha` sent even when none derivedby_a_reducer_registers_no_sha,
                                                          committed_nothing_does_not_hold
  close script: registers the box HEAD for every close    committed_nothing_does_not_hold (1 in stamps)
  gate: a blocker with no sha holds                       by_a_reducer_registers_no_sha,
                                                          committed_nothing_does_not_hold

Run: STORAGE_BACKEND=local python -m pytest mind_api/tests/test_delivery_gate_close_script_e2e.py -q
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from mind_api.src import lifecycle

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = REPO_ROOT / "core" / "scripts"
sys.path.insert(0, str(SCRIPTS / "tests"))
from _bash_helpers import BASH  # noqa: E402  (guard-580: explicit bash binary)

AGENT = "alpha"
BLOCKER = "g-777-1"
DEP = "g-777-2"

STUB_PATHS = """
_PD="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$_PD/../.." && pwd)"
CORE_ROOT="$PROJECT_ROOT/core"
WORLD_DIR="$PROJECT_ROOT/world"
META_DIR="$PROJECT_ROOT/meta"
AGENT_DIR="$PROJECT_ROOT/agents/alpha"
export PATH="$PROJECT_ROOT/shim:$PATH"
agent_dir() { printf '%s' "$PROJECT_ROOT/agents/$1"; }
retrieval_session_path() { printf '%s/session/retrieval-session.json' "$1"; }
"""

STUB_OK = """#!/usr/bin/env bash
cat >/dev/null 2>&1 || true
exit 0
"""

# The never-clobber probe behind do_verify's outcome_note write: an empty record.
STUB_QUERY = """#!/usr/bin/env bash
printf '[{"id":"%s","goal_id":"%s","outcome_note":""}]\\n' "$QGID" "$QGID"
exit 0
"""

PY_SHIM = """#!/usr/bin/env bash
exec "$PY_REAL" "$@"
"""

STUBBED = (
    "pending-deploys-gate.sh",
    "loop-state-save.sh",
    "aspirations-complete-by.sh",
    "execution-diary.sh",
    "board-post.sh",
    "team-state-clear-in-flight.sh",
    "iteration-push.sh",
)

# Real bytes, copied unmodified: the close script, the helpers it sources, the daemon client, the
# update-goal wrapper with everything it runs, the module that derives the unit's sha, and the
# digest filter the close pipes its goal-store writes through.
REAL = (
    "iteration-close.sh",
    "_goal-arg-normalize.sh",
    "closure-evidence-write.sh",
    "_python_launcher.sh",
    "_rt.py",
    "close-defer-invalidation.py",
    "aspirations-update-goal.sh",
    "_argv_strict.sh",
    "_runtime.sh",
    "_runtime_bash.py",
    "_body_stamp.py",
    "_delivery_gate.py",
    "record_echo_digest.py",
)


def _git(root, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=root,
                          check=True, capture_output=True, text=True, timeout=60).stdout.strip()


def _make_repo(root, shape):
    """-> the sha this unit left, or None when it left nothing of its own."""
    _git(root, "init", "-q")
    _git(root, "commit", "-q", "--allow-empty", "-m", "init")
    _git(root, "branch", "-m", "trunk")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    if shape == "own commit":
        _git(root, "commit", "-q", "--allow-empty", "-m", f"fix({BLOCKER}): the unit's own change")
        return _git(root, "rev-parse", "HEAD")
    # the  shape: HEAD is a local merge of origin/main over another unit's unlanded commit
    _git(root, "commit", "-q", "--allow-empty", "-m", "chore(g-111-1): another unit's work")
    _git(root, "checkout", "-q", "-b", "side", "refs/remotes/origin/main")
    _git(root, "commit", "-q", "--allow-empty", "-m", "upstream change")
    _git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(root, "checkout", "-q", "trunk")
    _git(root, "merge", "-q", "--no-ff", "-m", "Merge remote-tracking branch 'origin/main'",
         "refs/remotes/origin/main")
    return None


def _stage_in(project_root: Path) -> Path:
    """Lay the close script and its collaborators into the daemon's own project root."""
    core = project_root / "core" / "scripts"
    core.mkdir(parents=True)
    for name in REAL:
        (core / name).write_text((SCRIPTS / name).read_text(encoding="utf-8"), encoding="utf-8")
    (core / "_paths.sh").write_text(STUB_PATHS, encoding="utf-8")
    (core / "_platform.sh").write_text("", encoding="utf-8")
    (core / "aspirations-query.sh").write_text(STUB_QUERY, encoding="utf-8")
    for name in STUBBED:
        (core / name).write_text(STUB_OK, encoding="utf-8")
    for f in core.iterdir():
        f.chmod(0o755)
    shim = project_root / "shim"
    shim.mkdir()
    (shim / "python3").write_text(PY_SHIM, encoding="utf-8")
    (shim / "python3").chmod(0o755)
    (project_root / "core" / "logs").mkdir(parents=True, exist_ok=True)
    return core / "iteration-close.sh"


def _seed(project_root: Path) -> None:
    """A dependent blocked by the goal the close is about to finish."""
    row = {
        "id": "asp-777", "title": "Dependents", "status": "active", "priority": "LOW",
        "archived": False,
        "goals": [{"id": DEP, "title": "Needs the blocker's unit", "status": "blocked",
                   "blocked_by": [BLOCKER], "blocked_since": "2026-12-01T00:00:00",
                   "recurring": False}],
        "progress": {"completed_goals": 0, "total_goals": 1},
    }
    with (project_root / "world" / "aspirations.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")


def _stored(project_root, gid):
    live = project_root / "world" / "aspirations.jsonl"
    for line in live.read_text(encoding="utf-8").splitlines():
        if line.strip():
            for g in json.loads(line).get("goals", []):
                if g.get("id") == gid:
                    return g
    raise AssertionError(f"{gid} is not in the tmp world")


@pytest.fixture
def close(running_daemon, monkeypatch):
    """-> run(shape, role): stage, seed and run one close; -> (process, own sha, project root)."""
    from mind_api.src.endpoints import aspirations_write as aw
    monkeypatch.setattr(aw, "_uncommitted_work_eval",
                        lambda **kw: {"would_block": False, "dirty_framework_files": []})
    monkeypatch.setattr(aw, "_completion_artifact_eval",
                        lambda **kw: {"would_block": False, "missing_artifacts": [], "near_misses": {},
                                      "checked_paths": 0, "goal_id": kw.get("goal_id"),
                                      "override_applied": None, "skipped_reason": None})
    project_root, port = running_daemon

    def run(shape, role):
        import urllib.request
        own = _make_repo(project_root, shape)
        _seed(project_root)
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/aspirations/add-goal?asp_id=asp-001&source=world",
            data=json.dumps({"id": BLOCKER, "title": "The blocker unit", "status": "pending",
                             "origin_signal": "user_directive"}).encode("utf-8"), method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("X-Mind-Agent", AGENT)
        assert urllib.request.urlopen(req, timeout=15).status == 200
        script = _stage_in(project_root)
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "MIND_AGENT": AGENT,
            "PY_REAL": sys.executable,
            "QGID": BLOCKER,
            "RT_PORT_FILE": str(lifecycle.port_file(project_root)),
            "STORAGE_BACKEND": "local",
        }
        if role:
            env["BODY_ROLE"] = role
        proc = subprocess.run(
            [BASH, script.as_posix(), "--phase", "verify", "--goal", BLOCKER,
             "--status", "completed", "--source", "world", "--outcome", "routine"],
            env=env, cwd=project_root, capture_output=True, text=True, timeout=240)
        return proc, own, project_root
    return run


def test_a_worker_close_of_a_unit_with_an_unlanded_commit_keeps_the_dependent_blocked(close):
    proc, own, root = close("own commit", "worker")
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0, out
    blocker = _stored(root, BLOCKER)
    assert blocker["status"] == "completed" and blocker["commit_sha"] == own, (blocker, out)
    dep = _stored(root, DEP)
    assert dep["blocked_by"] == [BLOCKER] and dep["status"] == "blocked", (dep, out)
    assert f"delivery-hold: {DEP} keeps blocked_by {BLOCKER}" in out, out


def test_the_same_close_by_a_reducer_registers_no_sha_and_releases_the_dependent(close):
    proc, own, root = close("own commit", None)
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0, out
    assert "commit_sha" not in _stored(root, BLOCKER), out
    dep = _stored(root, DEP)
    assert dep["blocked_by"] == [] and dep["status"] == "pending", (dep, out)
    assert "delivery-hold" not in out, out


def test_a_worker_close_of_a_unit_that_committed_nothing_does_not_hold_on_the_merge_head(close):
    proc, own, root = close("merge head", "worker")
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0, out
    assert own is None
    assert "commit_sha" not in _stored(root, BLOCKER), out
    dep = _stored(root, DEP)
    assert dep["blocked_by"] == [] and dep["status"] == "pending", (dep, out)
    assert "delivery-hold" not in out, out
