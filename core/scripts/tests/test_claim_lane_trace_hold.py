"""aspirations-claim.sh refuses a claim the lane-trace helper holds, BEFORE the POST ().

The helper's own judgement (who is armed, which pick owes a trace, fail-open) is pinned in
test_lane_trace.py. Pinned here, the WRAPPER half: exit 10 from `lane-trace.sh --hold` refuses the
claim with exit 2 and a pm_first_trace_owed error and posts nothing; any other exit (0, a crash, a
usage error) claims as before; an override reason reaches the helper; a worker never runs the helper;
and a tree without it claims.

HARNESS: test_claim_start_flag.py's tmp tree (the real wrapper beside its real helpers), the rt_call
of test_claim_role_precheck.py that records each daemon call, and a stub lane-trace.sh that records
the argv of a --hold call and exits with the code the test names.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash" argv[0])
from test_claim_role_precheck import CLAIM_CALL, RUNTIME_STUB  # noqa: E402
from test_claim_start_flag import GOAL, LAUNCHER, _tree  # noqa: E402

HELPER_STUB = textwrap.dedent("""\
    if [ "$1" = "--hold" ]; then
        printf '%s\\n' "$@" >> "${STUB_HOLD_ARGS}"
        echo "[stub-helper] exit ${STUB_HOLD_RC}"
        exit "${STUB_HOLD_RC}"
    fi
    cat >/dev/null
    """)


def _run(tmp_path: Path, *args, hold_rc=0, worker=False, helper=True):
    """One claim of GOAL. -> (proc, daemon calls, the --hold argv the helper was handed)."""
    wrapper = _tree(tmp_path)
    scripts = wrapper.parent
    (scripts / "_runtime.sh").write_text(RUNTIME_STUB, encoding="utf-8", newline="")
    if helper:
        (scripts / "lane-trace.sh").write_text(HELPER_STUB, encoding="utf-8", newline="")
        chk = subprocess.run([BASH, "-n", str(scripts / "lane-trace.sh")], capture_output=True, text=True, timeout=60)
        assert chk.returncode == 0, f"stub helper does not parse: {chk.stderr}"
    logs = tmp_path / "logs"
    logs.mkdir()
    reply = tmp_path / "reply.json"
    reply.write_text(json.dumps({"ok": True, "goal": {"id": GOAL, "title": "T", "claimed_by": "alpha",
                                                      "status": "in-progress"}}), encoding="utf-8")
    env = dict(os.environ)
    for var in ("MIND_SID", "BODY_WM_PATH", "MIND_GOAL_ID"):
        env.pop(var, None)
    env.update({"MIND_AGENT": "alpha", "STUB_LAUNCHER": LAUNCHER, "STUB_REPLY": str(reply),
                "STUB_CALLS": str(tmp_path / "calls"), "STUB_HOLD_ARGS": str(tmp_path / "hold-args"),
                "STUB_HOLD_RC": str(hold_rc), "LOG_DIR": str(logs), "PULL_PAD": "0"})
    if worker:
        body_wm = tmp_path / "sessions" / "sid" / "working-memory.yaml"
        body_wm.parent.mkdir(parents=True)
        env["BODY_WM_PATH"] = str(body_wm)
    proc = subprocess.run([BASH, str(wrapper), GOAL, *args], capture_output=True, text=True,
                          timeout=120, cwd=str(tmp_path), env=env)

    def lines(name):
        f = tmp_path / name
        return f.read_text(encoding="utf-8").splitlines() if f.exists() else []

    return proc, lines("calls"), lines("hold-args")


def test_a_held_claim_is_refused_before_the_post(tmp_path):
    proc, calls, argv = _run(tmp_path, hold_rc=10)
    assert proc.returncode == 2, proc.stderr
    assert CLAIM_CALL not in calls, f"the claim was posted anyway: {calls}"
    assert proc.stdout.strip() == "", "a refused claim hands the caller no goal JSON"
    assert "[stub-helper] exit 10" in proc.stderr, "the helper's own reason reaches the caller"
    assert json.dumps({"error": "pm_first_trace_owed", "goal_id": GOAL}) in proc.stderr, proc.stderr
    assert argv == ["--hold", "--goal", GOAL, "--agent", "alpha", "--override-reason="], argv


@pytest.mark.parametrize("hold_rc", [0, 1, 2], ids=["allowed", "helper-crashed", "usage-error"])
def test_only_exit_ten_refuses(tmp_path, hold_rc):
    proc, calls, argv = _run(tmp_path, hold_rc=hold_rc)
    assert proc.returncode == 0, proc.stderr
    assert argv, "control: the helper was asked"
    assert calls.count(CLAIM_CALL) == 1, calls
    assert "pm_first_trace_owed" not in proc.stderr
    assert json.loads(proc.stdout)["id"] == GOAL


def test_the_override_reason_reaches_the_helper(tmp_path):
    proc, calls, argv = _run(tmp_path, "--override-lane-trace", "above the floor: 7d 40%")
    assert proc.returncode == 0, proc.stderr
    assert argv[-1] == "--override-reason=above the floor: 7d 40%", argv
    assert calls.count(CLAIM_CALL) == 1, calls


def test_a_worker_never_runs_the_helper(tmp_path):
    proc, calls, argv = _run(tmp_path, hold_rc=10, worker=True)
    assert proc.returncode == 0, proc.stderr
    assert argv == [], argv
    assert calls.count(CLAIM_CALL) == 1, calls


def test_a_tree_without_the_helper_claims(tmp_path):
    proc, calls, _ = _run(tmp_path, helper=False)
    assert proc.returncode == 0, proc.stderr
    assert calls.count(CLAIM_CALL) == 1, calls
