""": an unexpected exception in worker-code-landing-gate.py exits 3, never 1.

Python exits 1 on an exception nothing caught. iteration-close.sh reads rc 1 as the gate's own
REFUSAL (the reason is appended to the goal and the close stays open) and every other non-zero rc
as a gate fault that fails open with a WARN. main() caught nothing, so a bug or a transient fault
inside the gate refused a worker's close without the gate ever reaching a verdict (guard-5430,
rb-8913; measured in g-378-18588 with a replaced function that raised).

The case below runs the REAL script as __main__ (runpy) on one repo with one argv. With no fault
the run reaches a verdict, a genuine cherry-pick conflict, and exits 1. With the temp directory
the landing worktree needs made to fail it reaches no verdict and must exit 3. A usage error keeps
its own code, 2, so the handler is no wider than the contract (guard-1993: assert the verdict
paths still return theirs, not only the new one).

WCLG_GATE_UNDER_TEST points the same tests at another copy of the gate: pointed at the copy from
before g-378-18850 the fault case fails with rc 1, the refusal code (the mutation proof, guard-1475).
"""
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_worker_code_landing_selection_g353_02 as sel  # noqa: E402

# The gate run as __main__ with one stdlib call made to fail. A subprocess, not an in-process
# call, because the exit code under test is the process's own.
_DRIVER = (
    "import errno, os, runpy, sys, tempfile\n"
    "if os.environ.get('WCLG_TEST_FAULT') == 'disk-full':\n"
    "    def _disk_full(*a, **k):\n"
    "        raise OSError(errno.ENOSPC, 'No space left on device')\n"
    "    tempfile.mkdtemp = _disk_full\n"
    "sys.argv = sys.argv[1:]\n"
    "runpy.run_path(sys.argv[0], run_name='__main__')\n"
)


def _repo_with_a_conflicting_unit(tmp_path):
    """The unit's one commit and the target both edit core/x.py, so landing the unit's commit is
    a real cherry-pick conflict: the gate's verdict, and its refusal."""
    r = tmp_path / "repo"
    r.mkdir()
    sel.git(r, "init", "-q", ".")
    sel.git(r, "symbolic-ref", "HEAD", "refs/heads/main")
    sel.commit_file(r, "core/x.py", "base\n", "base")
    sel.git(r, "branch", "target")
    sel.git(r, "checkout", "-q", "target")
    sel.commit_file(r, "core/x.py", "target\n", "target edit")
    sel.git(r, "checkout", "-q", "-b", "work", "main")
    sel.commit_file(r, "core/x.py", "work\n", "fix(g-222-22): the unit's edit")
    return r


def _run_gate(tmp_path, repo, fault=None):
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text(json.dumps({"file": "core/x.py", "edit_ts": "2026-12-14T03:20:00",
                                  "sid": sel._SID}) + "\n", encoding="utf-8")
    env = dict(sel._ENV, PYTHONPATH=str(SCRIPTS), TMPDIR=str(tmp_path), TEMP=str(tmp_path),
               TMP=str(tmp_path))
    if fault:
        env["WCLG_TEST_FAULT"] = fault
    return subprocess.run(
        [sys.executable, "-c", _DRIVER, str(sel.GATE_PATH), "--goal", "g-222-22",
         "--source", "world", "--repo", str(repo), "--target-ref", "target",
         "--ledger", str(ledger), "--sid", sel._SID, "--claim-ts", "2026-12-14T03:19:00",
         "--no-fetch"],
        capture_output=True, text=True, cwd=str(tmp_path), env=env)


def test_an_unexpected_exception_exits_3_while_a_refusal_exits_1(tmp_path):
    repo = _repo_with_a_conflicting_unit(tmp_path)
    # The control: no fault, so the gate reaches its verdict. A refusal is rc 1 and says which.
    p = _run_gate(tmp_path, repo)
    assert p.returncode == 1, p.stderr or p.stdout
    refusal = json.loads(p.stdout.strip().splitlines()[-1])
    assert refusal["verdict"] == "CONFLICT", refusal
    # The fault: the same repo and argv, but the worktree's temp directory cannot be made.
    p = _run_gate(tmp_path, repo, fault="disk-full")
    assert p.returncode == 3, (
        f"an exception nothing caught exited {p.returncode}: Python's own 1 is the refusal code "
        f"the close acts on, so a crash must exit 3, the gate-fault code: {p.stderr[-600:]}")
    fault = json.loads(p.stdout.strip().splitlines()[-1])
    assert fault["verdict"] == "INCONCLUSIVE", fault
    assert "OSError" in fault["reason"] and "No space left on device" in fault["reason"], fault
    assert "Traceback" in p.stderr, p.stderr


def test_a_usage_error_keeps_its_own_code(tmp_path):
    # SystemExit is not an Exception: argparse's usage error stays rc 2, which the close also
    # fails open on, so the handler is no wider than the documented contract.
    p = subprocess.run([sys.executable, str(sel.GATE_PATH)], capture_output=True, text=True,
                       cwd=str(tmp_path), env=dict(sel._ENV, PYTHONPATH=str(SCRIPTS)))
    assert p.returncode == 2, p.stderr
    assert "--goal" in p.stderr, p.stderr
