#!/usr/bin/env python3
"""Mutation-proof test for mind-free-pr-gate.py ().

MUTATION PROOF: this test PASSES with the gate in place (the gate denies a
raw gh pr create carrying a Mind term on a Mind-free repo) and FAILS without
it (the gate would approve, and the test's assertion that a deny fires would
not hold). A positive control asserts that a clean PR command is approved.

Run: python3 -m pytest core/scripts/tests/test_mind_free_pr_gate.py -v
"""
from __future__ import annotations

import json
import subprocess
import sys
import os
import shutil
import tempfile
from pathlib import Path

# Resolve the gate script relative to this test file's location
_GATE_PY = Path(__file__).resolve().parent.parent / "mind-free-pr-gate.py"

sys.path.insert(0, str(_GATE_PY.parent))
import hook_dispatch  # noqa: E402  (reads a hook's answer the way the harness does)


def _run_gate(payload: dict, project_root: Path | None = None) -> tuple[int, str]:
    """Run the gate Python body with a JSON payload on stdin.

    PROJECT_ROOT is a fresh temporary directory unless the caller passes one,
    so an override row never lands in the repo. It used to be three .parent
    calls from this file, which is <repo>/core: every run of the override test
    appended a row to core/core/logs/mind-free-pr-overrides.jsonl inside the
    checkout (g-378-18822).

    Returns (exit_code, stdout).
    """
    with tempfile.TemporaryDirectory() as scratch:
        root = project_root if project_root is not None else Path(scratch)
        proc = subprocess.run(
            [sys.executable, str(_GATE_PY)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            timeout=10,
            env={**os.environ, "PROJECT_ROOT": str(root)},
        )
    return proc.returncode, proc.stdout


def _denied(rc: int, stdout: str) -> str:
    """Assert the harness's structured deny, and return the reason it hands the agent."""
    assert rc == 0, f"Expected a structured deny (rc=0) but got rc={rc}, stdout={stdout!r}"
    answer = json.loads(stdout)["hookSpecificOutput"]
    assert answer["permissionDecision"] == "deny", answer
    return answer["permissionDecisionReason"]


# --- Test 1: DENY — raw gh pr create with a Mind term on a Mind-free repo ---
# This is the mutation-proof core: without the gate, this command would be
# approved (the test asserts a deny, which only happens WITH the gate).

def test_deny_gh_pr_create_with_goal_id_on_zak_code():
    """A raw gh pr create carrying a goal id on --repo Zak-Code is DENIED."""
    payload = {
        "tool_input": {
            "command": (
                'gh pr create --repo Zak-Code --title "Fix g-374-16998 loop stall" '
                '--body "Closes g-374-16998" --head feature/g-374-16998'
            )
        }
    }
    rc, stdout = _run_gate(payload)
    assert "guard-7462" in _denied(rc, stdout)


def test_deny_gh_pr_create_with_guard_id_on_zak_code():
    """A raw gh pr create carrying a guard id on --repo Zak-Code is DENIED."""
    payload = {
        "tool_input": {
            "command": (
                'gh pr create --repo Zak-Code --title "Add guard-4521 check" '
                '--body "Implements guard-4521"'
            )
        }
    }
    rc, stdout = _run_gate(payload)
    _denied(rc, stdout)


def test_deny_gh_pr_merge_with_mind_term_on_zak_code():
    """A raw gh pr merge carrying a Mind term on --repo Zak-Code is DENIED."""
    payload = {
        "tool_input": {
            "command": (
                'gh pr merge 993 --repo Zak-Code --subject "Merge g-374-16998 fix"'
            )
        }
    }
    rc, stdout = _run_gate(payload)
    _denied(rc, stdout)


def test_deny_git_push_with_mind_term_on_zak_code():
    """A raw git push carrying a Mind term on --repo Zak-Code is DENIED."""
    payload = {
        "tool_input": {
            "command": (
                'git push origin feature/g-378-17417 --repo Zak-Code'
            )
        }
    }
    rc, stdout = _run_gate(payload)
    _denied(rc, stdout)


# --- Test 2: APPROVE — clean PR on a Mind-free repo (positive control) ---

def test_approve_gh_pr_create_clean_on_zak_code():
    """A raw gh pr create with NO Mind terms on --repo Zak-Code is APPROVED."""
    payload = {
        "tool_input": {
            "command": (
                'gh pr create --repo Zak-Code --title "Fix agent loop stall detection" '
                '--body "Adds a stall-detection wrapper to the agent loop" '
                '--head feature/agent-loop-stall'
            )
        }
    }
    rc, stdout = _run_gate(payload)
    assert rc == 0, f"Expected approve (rc=0) but got rc={rc}, stdout={stdout!r}"


def test_approve_gh_pr_create_clean_on_other_repo():
    """A raw gh pr create with a Mind term on a NON-Mind-free repo is APPROVED."""
    payload = {
        "tool_input": {
            "command": (
                'gh pr create --repo Ayoai-Mind --title "Fix g-378-17915 gate" '
                '--body "Closes g-378-17915"'
            )
        }
    }
    rc, stdout = _run_gate(payload)
    assert rc == 0, f"Expected approve (rc=0) but got rc={rc}, stdout={stdout!r}"


# --- Test 3: APPROVE — no raw-route command ---

def test_approve_non_pr_command():
    """A command that is not gh pr create/merge or git push is APPROVED."""
    payload = {
        "tool_input": {
            "command": 'gh pr view 993 --repo Zak-Code --json title'
        }
    }
    rc, stdout = _run_gate(payload)
    assert rc == 0, f"Expected approve (rc=0) but got rc={rc}, stdout={stdout!r}"


# --- Test 4: APPROVE — override token ---

def test_approve_with_override_token():
    """A raw gh pr create with a Mind term AND a valid override is APPROVED."""
    payload = {
        "tool_input": {
            "command": (
                'MIND_FREE_PR_OVERRIDE="legitimate cross-reference for internal review" '
                'gh pr create --repo Zak-Code --title "Fix g-374-16998" --body "ref g-374-16998"'
            )
        }
    }
    rc, stdout = _run_gate(payload)
    assert rc == 0, f"Expected approve (rc=0) but got rc={rc}, stdout={stdout!r}"


# --- Test 4b: the override row is written outside the checkout () ---

_OVERRIDE_PAYLOAD = {
    "tool_input": {
        "command": (
            'MIND_FREE_PR_OVERRIDE="legitimate cross-reference for internal review" '
            'gh pr create --repo Zak-Code --title "Fix g-374-16998" --body "ref g-374-16998"'
        )
    }
}


def test_default_helper_writes_nothing_into_the_repo():
    """An override run through the default helper leaves the checkout untouched.

    Fails on the old helper, whose PROJECT_ROOT was <repo>/core: the row was
    appended to the path below, a file git tracked, so a box that ran this test
    and then pulled a change to that file could not merge.
    """
    stray = Path(__file__).resolve().parent.parent.parent / "core" / "logs" / "mind-free-pr-overrides.jsonl"
    before = stray.read_bytes() if stray.exists() else None
    rc, stdout = _run_gate(_OVERRIDE_PAYLOAD)
    assert rc == 0, f"Expected approve (rc=0) but got rc={rc}, stdout={stdout!r}"
    after = stray.read_bytes() if stray.exists() else None
    assert after == before, f"the override row was written into the checkout: {stray}"


def test_unset_project_root_logs_under_the_gates_own_repo(tmp_path):
    """With PROJECT_ROOT unset, the row goes under the gate's own repo, not the cwd.

    The gate used to fall back to the working directory, so a run from core/
    created core/core/logs. The gate and the helper it answers through are copied
    into a scratch repo here so the real override log stays untouched.
    """
    repo = tmp_path / "repo"
    gate = repo / "core" / "scripts" / _GATE_PY.name
    gate.parent.mkdir(parents=True)
    for name in (_GATE_PY.name, "hook_helpers.py", "_stdio.py"):
        shutil.copy2(_GATE_PY.with_name(name), gate.with_name(name))
    cwd = tmp_path / "elsewhere"
    cwd.mkdir()
    env = {k: v for k, v in os.environ.items() if k != "PROJECT_ROOT"}
    proc = subprocess.run(
        [sys.executable, str(gate)],
        input=json.dumps(_OVERRIDE_PAYLOAD),
        capture_output=True,
        text=True,
        timeout=10,
        env=env,
        cwd=cwd,
    )
    assert proc.returncode == 0, f"Expected approve (rc=0) but got rc={proc.returncode}, stdout={proc.stdout!r}"
    log = repo / "core" / "logs" / "mind-free-pr-overrides.jsonl"
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert [row["repo"] for row in rows] == ["Zak-Code"]
    assert not (cwd / "core").exists(), "the gate wrote under its working directory"


# --- Test 5: APPROVE — empty/no payload (fail-open) ---

def test_approve_empty_payload():
    """An empty payload is APPROVED (fail-open)."""
    payload = {}
    rc, stdout = _run_gate(payload)
    assert rc == 0, f"Expected approve (rc=0) but got rc={rc}, stdout={stdout!r}"


def test_approve_no_command_in_payload():
    """A payload with no command field is APPROVED (fail-open)."""
    payload = {"tool_input": {}}
    rc, stdout = _run_gate(payload)
    assert rc == 0, f"Expected approve (rc=0) but got rc={rc}, stdout={stdout!r}"


# --- Test 6: the reason reaches the agent, through the wrapper as registered ---

def test_the_agent_is_told_why():
    """The gate used to exit 2 with its reason on stdout. On exit 2 the harness reads
    stderr alone, which the wrapper drops: the agent got "No stderr output"."""
    root = _GATE_PY.parents[2]
    registry = json.loads((root / "core" / "config" / "hook-registry.json").read_text(encoding="utf-8"))
    hooks = [h for block in registry["hooks"]["PreToolUse"] for h in block["hooks"]
             if h["command"].endswith("/mind-free-pr-gate.sh")]
    assert len(hooks) == 1, hooks
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Bash",
               "tool_input": {"command": 'gh pr create --repo Zak-Code --title "Fix g-374-16998 loop stall"'}}
    answer = hook_dispatch.run_parallel("PreToolUse", json.dumps(payload).encode("utf-8"), hooks, str(root),
                                        {**os.environ, "CLAUDE_PROJECT_DIR": str(root)}, 60, tool_name="Bash")[0]
    assert answer["decision"] == "deny", answer
    for said in ("guard-7462", "g-374-16998", "MIND_FREE_PR_OVERRIDE"):
        assert said in "\n".join(answer["reasons"]), answer
