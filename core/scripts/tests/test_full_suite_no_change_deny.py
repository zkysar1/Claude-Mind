#!/usr/bin/env python3
"""Pins for the full-suite gate's one DENY: a worker Body starting the Mind full
suite in a checkout that carries no framework change of its own.

The advisory contract of the same gate is pinned in
test_full_suite_imperative_gate.py. This file pins the refusal, and each of its
three conditions separately, because every one of them is what keeps a refusing
gate from stalling legitimate work:

  * the worker marker, which bash-agent-inject.py writes into the command;
  * the launch predicate, which must fire on a real run and never on a mention;
  * the git question, which refuses on a positive "no change" only, never on a
    checkout git cannot read.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

from _full_suite_imperative import (  # noqa: E402
    NO_CHANGE_OVERRIDE,
    NO_CHANGE_REFUSAL,
    OVERRIDE_TOKEN,
    WORKER_MARKER,
    framework_change_state,
    full_suite_launch,
    launch_plan,
    runner_dir,
)

GATE = SCRIPT_DIR / "full-suite-imperative-gate.py"
WORKER = 'export BODY_WM_PATH="/x/working-memory.yaml"; ' + WORKER_MARKER + " "
LAUNCH = "bash core/scripts/run-full-suite.sh > /var/tmp/suite.log 2>&1"


# --------------------------------------------------------------------------
# The launch predicate: a real run, never a mention
# --------------------------------------------------------------------------

@pytest.mark.parametrize(
    "command",
    [
        "bash core/scripts/run-full-suite.sh > /x/log 2>&1",
        "cd /opt/mind && bash core/scripts/run-full-suite.sh > l 2>&1; rc=$?",
        "nohup env MIND_AGENT=a MIND_SID=s STORAGE_BACKEND=local bash core/scripts/run-full-suite.sh > l 2>&1 &",
        "py -3 core/scripts/run-full-suite.py --chunks 8",
        "STORAGE_BACKEND=local bash core/scripts/run-full-suite.sh --chunks 16",
        WORKER + "bash core/scripts/run-full-suite.sh",
        "cd /opt/mind\nbash core/scripts/run-full-suite.sh > l 2>&1",
        "timeout 14400 bash core/scripts/run-full-suite.sh > l",
        "core/scripts/run-full-suite.sh",
        "bash -x core/scripts/run-full-suite.sh",
        # a trailing comment must not swallow the next line's launch, and an
        # apostrophe in a comment must not open a quote
        "cd /opt/mind  # go home\nbash core/scripts/run-full-suite.sh > l",
        "# don't pipe the runner\nbash core/scripts/run-full-suite.sh > l 2>&1",
        "if true; then bash core/scripts/run-full-suite.sh; fi",
        "nice -n 10 bash core/scripts/run-full-suite.sh",
        # a separator that runs into a redirection still ends the statement
        "echo hi;>l bash core/scripts/run-full-suite.sh",
    ],
)
def test_a_real_launch_is_seen(command):
    assert full_suite_launch(command), command


@pytest.mark.parametrize(
    "command",
    [
        'grep -E "x|run-full-suite|y" notes.md',
        "cat core/scripts/run-full-suite.sh | head -60",
        "bash core/scripts/run-full-suite.sh --help 2>&1 | head -50",
        "python3 - <<'EOF'\nbash core/scripts/run-full-suite.sh\nEOF",
        "cat > n.txt <<EOF\nrun bash core/scripts/run-full-suite.sh later\nEOF",
        'echo "bash core/scripts/run-full-suite.sh"',
        "echo hi # bash core/scripts/run-full-suite.sh",
        "bash core/scripts/proc-match.sh run-full-suite",
        "bash -c 'bash core/scripts/run-full-suite.sh'",
        "bash -n core/scripts/run-full-suite.sh",
        "ls core/scripts/run-full-suite.sh",
        "sed -n 1,40p core/scripts/run-full-suite.sh",
        "bash core/scripts/run-full-suite.sh --triage > t.log 2>&1",
        "py -3 core/scripts/run-full-suite.py --print-out-dir",
        # shlex cannot split it: no answer, so no launch
        "echo 'unbalanced; bash core/scripts/run-full-suite.sh",
    ],
)
def test_a_mention_or_a_no_run_flag_is_not_a_launch(command):
    assert not full_suite_launch(command), command


@pytest.mark.parametrize(
    "command,cwd,expected",
    [
        ("bash core/scripts/run-full-suite.sh", "/r", "/r/core/scripts"),
        ("cd /opt/mind && bash core/scripts/run-full-suite.sh", "/elsewhere", "/opt/mind/core/scripts"),
        ("cd sub && bash ../core/scripts/run-full-suite.sh", "/r", "/r/core/scripts"),
        ("bash /abs/core/scripts/run-full-suite.sh", None, "/abs/core/scripts"),
        # the text cannot tell where the runner is: no answer
        ("cd ~ && bash core/scripts/run-full-suite.sh", "/r", None),
        ("cd $WT && bash core/scripts/run-full-suite.sh", "/r", None),
        ("env -C /w bash core/scripts/run-full-suite.sh", "/r", None),
        ("bash core/scripts/run-full-suite.sh", None, None),
    ],
)
def test_runner_dir_follows_the_cds(command, cwd, expected):
    assert runner_dir(launch_plan(command), cwd) == expected


# --------------------------------------------------------------------------
# The git question, on real throwaway checkouts
# --------------------------------------------------------------------------

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
    # the box's own config (signing, hooks, default branch) stays out of it
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
}


def _git(repo, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(_GIT_ENV)
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)


def _write(repo, rel, text="x\n"):
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _commit(repo, rel, text):
    _write(repo, rel, text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "c")


@pytest.fixture
def checkout(tmp_path):
    """A checkout level with origin/main: the runner, a test, agent state."""
    repo = tmp_path / "mind"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
    _write(repo, "core/scripts/run-full-suite.sh", "#!/bin/sh\n")
    _write(repo, "core/scripts/tests/test_x.py", "def test_x():\n    pass\n")
    _write(repo, "agents/a/changelog.jsonl", "{}\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    return repo


def test_level_with_origin_main_is_no_change(checkout):
    assert framework_change_state(str(checkout)) is False


def test_an_own_commit_in_agent_state_only_is_no_change(checkout):
    _commit(checkout, "agents/a/changelog.jsonl", "{}\n{}\n")
    _write(checkout, "agents/a/session.txt")
    assert framework_change_state(str(checkout)) is False


def test_an_own_commit_under_core_is_a_change(checkout):
    _commit(checkout, "core/scripts/tool.py", "print(1)\n")
    assert framework_change_state(str(checkout)) is True


def test_an_uncommitted_edit_is_a_change(checkout):
    _write(checkout, "core/scripts/tests/test_x.py", "def test_x():\n    assert 1\n")
    assert framework_change_state(str(checkout)) is True


def test_an_untracked_file_is_a_change(checkout):
    _write(checkout, "mind_api/src/new.py")
    assert framework_change_state(str(checkout)) is True


def _age(repo, rel, days):
    old = time.time() - days * 86400
    os.utime(repo / rel, (old, old))


def test_an_untracked_file_two_days_old_is_a_leftover_not_a_change(checkout):
    # Measured 2026-11-28 on one worker Body: three untracked core/scripts files,
    # 15 and 30 days old, read as a change at every launch, and a routine unit
    # that had edited nothing waited 3.2 hours on the suite.
    _write(checkout, "core/scripts/leftover.py")
    _age(checkout, "core/scripts/leftover.py", 2)
    assert framework_change_state(str(checkout)) is False


def test_a_new_untracked_file_beside_a_leftover_is_a_change(checkout):
    # git lists the leftover first: a stale file must not end the look.
    _write(checkout, "core/scripts/leftover.py")
    _age(checkout, "core/scripts/leftover.py", 2)
    _write(checkout, "core/scripts/new_tool.py")
    assert framework_change_state(str(checkout)) is True


def test_an_untracked_file_that_cannot_be_dated_is_no_answer(checkout, monkeypatch):
    # Gone between the listing and the stat: no answer, so nothing is refused.
    _write(checkout, "core/scripts/gone.py")
    real = os.lstat

    def lstat(path, *args, **kwargs):
        if str(path).endswith("gone.py"):
            raise FileNotFoundError(path)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "lstat", lstat)
    assert framework_change_state(str(checkout)) is None


def test_the_answer_does_not_depend_on_the_subdirectory_asked_from(checkout):
    # The gate asks from the runner's own directory (core/scripts); a pathspec
    # read relative to it would match nothing and call every change "none".
    _write(checkout, ".claude/rules/new.md")
    assert framework_change_state(str(checkout / "core" / "scripts")) is True


def test_behind_origin_main_is_no_change(checkout):
    # Measured on a worker Body: HEAD 9.5 h behind origin/main. Changes the
    # fleet landed since are not this checkout's own, so they test nothing new.
    _commit(checkout, "core/scripts/landed_elsewhere.py", "print(2)\n")
    _git(checkout, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(checkout, "reset", "-q", "--hard", "HEAD~1")
    assert framework_change_state(str(checkout)) is False


def test_no_origin_main_is_no_answer(checkout):
    _git(checkout, "update-ref", "-d", "refs/remotes/origin/main")
    assert framework_change_state(str(checkout)) is None


def test_not_a_checkout_is_no_answer(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    assert framework_change_state(str(tmp_path)) is None


# --------------------------------------------------------------------------
# The gate, end to end
# --------------------------------------------------------------------------

def _run(command, cwd):
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd)}
    env = {k: v for k, v in os.environ.items() if k != "PROJECT_ROOT"}
    proc = subprocess.run([sys.executable, str(GATE)], input=json.dumps(payload),
                          capture_output=True, text=True, timeout=60, env=env)
    assert proc.returncode == 0, proc.stderr
    hso = json.loads(proc.stdout).get("hookSpecificOutput", {}) if proc.stdout.strip() else {}
    return hso.get("permissionDecision"), hso.get("permissionDecisionReason", "")


def test_a_worker_no_change_launch_is_refused(checkout):
    decision, reason = _run(WORKER + LAUNCH, checkout)
    assert decision == "deny"
    assert reason == NO_CHANGE_REFUSAL
    assert NO_CHANGE_OVERRIDE in reason


def test_the_override_lets_the_run_through(checkout):
    decision, _ = _run(WORKER + NO_CHANGE_OVERRIDE + '="baseline" ' + LAUNCH, checkout)
    assert decision == "allow"


def test_the_advisory_override_does_not_wave_the_refusal_through(checkout):
    decision, _ = _run(WORKER + LAUNCH + "  # " + OVERRIDE_TOKEN, checkout)
    assert decision == "deny"


def test_a_session_that_is_not_a_worker_gets_the_advisory(checkout):
    decision, _ = _run(LAUNCH, checkout)
    assert decision == "allow"


def test_a_worker_with_a_change_gets_the_advisory(checkout):
    _write(checkout, "core/scripts/tool.py")
    decision, _ = _run(WORKER + LAUNCH, checkout)
    assert decision == "allow"


def test_a_worker_outside_any_checkout_is_never_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    decision, _ = _run(WORKER + LAUNCH, tmp_path)
    assert decision == "allow"


def test_a_worker_mentioning_the_runner_is_never_refused(checkout):
    decision, _ = _run(WORKER + "grep -n run-full-suite core/scripts/*.sh", checkout)
    assert decision is None


# --------------------------------------------------------------------------
# Contracts with the two files the predicate reads about
# --------------------------------------------------------------------------

def test_the_inject_hook_still_writes_the_worker_marker():
    source = (SCRIPT_DIR / "bash-agent-inject.py").read_text(encoding="utf-8")
    assert WORKER_MARKER in source, (
        "bash-agent-inject.py no longer writes %r: the refusal can never fire" % WORKER_MARKER
    )


def test_the_runner_still_answers_its_no_run_flags_without_a_run():
    source = (SCRIPT_DIR / "run-full-suite.sh").read_text(encoding="utf-8")
    assert "-h|--help|--print-out-dir)" in source
    assert '"$_arg" = "--triage"' in source
