"""test_claim_independent_read_advisory.py - the claim wrapper says the gate's flag
(g-378-18924).

The daemon answers a claim it let through with "warnings" when the
independent-read gate's text check finds the claimer named as excluded (a read
whose prose says "not by <agent>" but which carries no not_by). A flag is worth
nothing unless the claimer sees it: aspirations-claim.sh prints each warning on
stderr as "[aspirations-claim] ADVISORY: <text>", and stdout stays the goal JSON.

Runs the real wrapper over the stub tree of test_claim_closed_pipe_effects.py;
only the daemon reply is canned.

MUTANT IT KILLS: deleting the wrapper's warnings loop reds the first case.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])
from test_claim_closed_pipe_effects import CLAIM, GOAL, LAUNCHER, _tree  # noqa: E402

FLAG = ("independent-read-gate: this read's text names 'alpha' as excluded "
        "(\"...not by alpha...\"), fixture text")
ADVISORY = "[aspirations-claim] ADVISORY: "
RECORD = {"id": GOAL, "title": "Review: PR 901", "claimed_by": "alpha"}


def _claim(tmp_path: Path, reply: dict) -> subprocess.CompletedProcess:
    """Run one claim of GOAL through the real wrapper with a canned reply."""
    wrapper = _tree(tmp_path, CLAIM.read_text(encoding="utf-8"))
    (wrapper.parent / "board-triage.sh").write_text(
        "cat >/dev/null\nexit 0\n", encoding="utf-8", newline="")
    logs = tmp_path / "logs"
    logs.mkdir()
    canned = tmp_path / "reply.json"
    canned.write_text(json.dumps(reply), encoding="utf-8")
    env = dict(os.environ)
    for var in ("MIND_SID", "BODY_WM_PATH", "MIND_GOAL_ID"):
        env.pop(var, None)
    env.update({
        "MIND_AGENT": "alpha",
        "STORAGE_BACKEND": "local",
        "STUB_LAUNCHER": LAUNCHER,
        "STUB_REPLY": str(canned),
        "STUB_FIRST_RC": "",
        "STUB_COUNT": str(tmp_path / "calls"),
        "LOG_DIR": str(logs),
        "PULL_PAD": "0",
    })
    return subprocess.run([BASH, str(wrapper), GOAL], capture_output=True, text=True,
                          timeout=120, cwd=str(tmp_path), env=env)


def test_a_claim_warning_is_said_on_stderr_and_stdout_stays_the_goal(tmp_path):
    proc = _claim(tmp_path, {"ok": True, "goal": RECORD, "warnings": [FLAG]})
    assert proc.returncode == 0, proc.stderr
    assert ADVISORY + FLAG in proc.stderr, proc.stderr
    assert json.loads(proc.stdout)["id"] == GOAL
    assert FLAG not in proc.stdout


def test_a_claim_with_no_warnings_says_no_advisory(tmp_path):
    proc = _claim(tmp_path, {"ok": True, "goal": RECORD})
    assert proc.returncode == 0, proc.stderr
    assert "independent-read-gate" not in proc.stderr, proc.stderr
    assert json.loads(proc.stdout)["id"] == GOAL
