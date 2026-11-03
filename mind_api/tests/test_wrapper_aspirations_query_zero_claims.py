"""End-to-end test for consolidate Step 8.9's claim-release query ().

`.claude/skills/aspirations-consolidate/SKILL.md` Step 8.9 runs
`aspirations-query.sh --goal-field claimed_by <agent> --goal-status
pending,in-progress,blocked` with no catch. aspirations-query.sh maps the
endpoint's 400 to exit 1, and a fleet with zero outstanding claims carries no
`claimed_by` on any record, so /stop consolidation failed its claim-release step
in the common state of a small world. The endpoint-level pins are in
test_runtime_aspirations_query.py; this one runs the real wrapper against the
real daemon, because the exit code is decided in the wrapper.

Strategy as in test_wrapper_goal_field_append.py: running_daemon spawns a daemon
in a tmp project_root and RT_DIR points the wrapper at it.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from mind_api.tests.test_wrapper_aspirations_update_goal import _read_goal, _seed_goal

REPO_ROOT = Path(__file__).resolve().parents[2]
QUERY_WRAPPER = REPO_ROOT / "core" / "scripts" / "aspirations-query.sh"


def _query(args: list[str], *, project_root: Path):
    env = os.environ.copy()
    env["MIND_AGENT"] = "alpha"
    env["MSYS_NO_PATHCONV"] = "1"
    env["RT_DIR"] = str(project_root / "mind_api" / "state")
    proc = subprocess.run(
        [shutil.which("bash") or "bash", QUERY_WRAPPER.as_posix(), *args],
        env=env, capture_output=True, text=True, check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def test_claim_release_query_exits_zero_on_a_zero_claim_corpus(running_daemon):
    project_root, port = running_daemon
    goal_id = _seed_goal(project_root, port)
    # The premise, asserted: a goal exists (so the store is not goalless) and
    # nothing carries `claimed_by` (so the census-only refusal would have fired).
    assert "claimed_by" not in _read_goal(project_root, goal_id)

    rc, out, err = _query(
        ["--goal-field", "claimed_by", "alpha",
         "--goal-status", "pending,in-progress,blocked"],
        project_root=project_root)
    assert rc == 0, f"Step 8.9's query exited {rc}: stderr={err}"
    assert json.loads(out) == []


def test_the_same_wrapper_still_refuses_a_name_the_schema_does_not_know(running_daemon):
    """Positive control for the test above: the wrapper really does exit non-zero
    on the refusal, so a green result there is the endpoint answering, not the
    wrapper swallowing the error."""
    project_root, port = running_daemon
    _seed_goal(project_root, port)

    rc, _out, err = _query(
        ["--goal-field", "claimed_bye", "alpha",
         "--goal-status", "pending,in-progress,blocked"],
        project_root=project_root)
    assert rc != 0
    assert "unknown_goal_field" in err or "unknown goal field" in err, err
