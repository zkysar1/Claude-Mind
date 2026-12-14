"""Daemon roundtrip for the proving-lane-serves advisory ().

Files a goal through the REAL add-goal endpoint (in-process daemon) into an
OPEN outcome's proven_by lane and asserts the warning surfaces end-to-end:
  * no serves_outcome -> the advisory warning reaches the caller (stderr via
    the wrapper, or the 200 body's warnings[]), and the goal is STILL filed;
  * with serves_outcome naming the lane's outcome -> no warning.

Mirrors test_wrapper_aspirations_add_goal.py: running_daemon fixture spawns an
in-process daemon in a tmp project_root; RT_DIR redirects daemon discovery.
Run: STORAGE_BACKEND=local py -3 -m pytest mind_api/tests/test_proving_lane_serves_daemon.py -q
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml


REPO_ROOT = Path(__file__).resolve().parents[2]
WRAPPER = REPO_ROOT / "core" / "scripts" / "aspirations-add-goal.sh"

ACCEPTANCE = "Observed twice unprompted in normal operation."


def _bash() -> str:
    return shutil.which("bash") or "bash"


def _seed_outcome_ledger(project_root: Path, *, asp_id: str = "asp-001") -> None:
    """Write world/knowledge/outcomes.yaml with one OPEN outcome in asp_id's lane."""
    world = project_root / "world"
    kdir = world / "knowledge"
    kdir.mkdir(parents=True, exist_ok=True)
    oc = {"id": "oc-001", "statement": "A fixture capability is demonstrated end to end.",
          "serves": "Fixture vision line.", "required_level": "organic",
          "level": "instructed", "acceptance": ACCEPTANCE,
          "proven_by": [asp_id], "gates": [], "depends_on": [],
          "evidence": [{"date": "2026-12-01", "ref": "g-901-01", "level": "instructed",
                        "note": "directed run"}],
          "updated": "2026-12-05"}
    (kdir / "outcomes.yaml").write_text(yaml.safe_dump({"outcomes": [oc]}, sort_keys=False),
                                        encoding="utf-8")


def _run(args, *, stdin: str, project_root: Path, agent: str = "alpha"):
    from mind_api.src import lifecycle

    # The fixture daemon publishes its port under lifecycle.runtime_dir, which honors an ambient RUNTIME_DIR (a
    # deployment-shaped run sets one). Pin the wrapper to that dir, and fail when the port file is not there
    # rather than reach this box's live daemon.
    rt_dir = lifecycle.runtime_dir(project_root)
    port_file = rt_dir / "daemon.port"
    assert port_file.is_file(), f"fixture port file missing: {port_file}"
    env = os.environ.copy()
    env["MIND_AGENT"] = agent
    env["MSYS_NO_PATHCONV"] = "1"
    env["RT_DIR"] = str(rt_dir)
    env["RT_PORT_FILE"] = str(port_file)
    proc = subprocess.run(
        [_bash(), WRAPPER.as_posix(), *args],
        env=env, input=stdin, capture_output=True, text=True, check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def _goal(**extra):
    g = {"title": "Build: proving-lane roundtrip " + str(len(extra)),
         "status": "pending", "origin_signal": "user_directive",
         "description": "x" * 120}
    g.update(extra)
    return g


def test_filing_into_proving_lane_without_serves_outcome_warns(running_daemon):
    """A goal filed into an OPEN outcome's lane with no serves_outcome warns,
    and is still filed (warn-only)."""
    project_root, _ = running_daemon
    _seed_outcome_ledger(project_root)
    rc, out, err = _run(["asp-001"], stdin=json.dumps(_goal()),
                        project_root=project_root)
    assert rc == 0, f"wrapper exit {rc}: stderr={err}"
    # warn-only: the goal IS filed.
    parsed = json.loads(out)
    assert parsed["id"].startswith("g-001-")
    # the advisory reached the caller.
    assert "proving-lane-serves-advisory" in err
    assert "oc-001" in err


def test_filing_with_serves_outcome_is_silent(running_daemon):
    """SKIPPED on this box: serves_outcome is NOT in _goal_fields.GOAL_KNOWN_FIELDS
    here (g-391-63 is NOT-ON-MAIN), so the goal-field-allowlist gate refuses any
    filing carrying it (`unknown_goal_field`) BEFORE the proving-lane advisory
    runs. The "silent when serves_outcome present" branch is covered by the gate
    unit tests (test_proving_lane_serves.py::test_serves_outcome_string_silences
    and ::test_serves_outcome_list_silences), which call evaluate() directly and
    are not gated by the field allowlist. When g-391-63 lands and registers the
    field, this daemon branch can be re-enabled."""
    pytest.skip("serves_outcome unregistered on this box; unit tests cover the branch")


def test_filing_outside_proving_lane_is_silent(running_daemon):
    """A goal filed into a lane that is NOT in any open outcome's proven_by is silent."""
    project_root, _ = running_daemon
    _seed_outcome_ledger(project_root, asp_id="asp-999")  # ledger lane != filed lane
    rc, out, err = _run(["asp-001"], stdin=json.dumps(_goal()),
                        project_root=project_root)
    assert rc == 0, f"wrapper exit {rc}: stderr={err}"
    parsed = json.loads(out)
    assert parsed["id"].startswith("g-001-")
    assert "proving-lane-serves-advisory" not in err