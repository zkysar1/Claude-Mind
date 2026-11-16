""": do_verify runs the closure-evidence gate for a SKIPPED close too.

The gate refuses a note that says the goal itself is still open (the module and CLI
tests are in test_closure_evidence_gate.py). Before this goal do_verify called it for
completed closes only, so zc-02's skipped close of g-383-21 on such a note went
through, and the owner's goal left the queue (2026-11-14 03:28Z).

HOW THIS RUNS THE REAL CODE. The gate's block is sliced out of do_verify at test time
and run inside a function, with SCRIPT_DIR pointing at a stand-in gate that records
its argv and exits with a chosen code. No store is read and nothing is written. A
blocked close does not run it: blocked keeps the goal in the queue, and its note may
truthfully say the goal is open.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_script import run_bash_text  # noqa: E402
from test_post_status_stamps_are_non_fatal import STATUS_WRITE, _do_verify_body  # noqa: E402

HEAD = "# \u2500\u2500 Closure-evidence gate"
NEXT = "# \u2500\u2500 Close-review gate"


def _block() -> str:
    body = _do_verify_body()
    # The markers carry no goal id: the plant strips ids from comments. Without the id each
    # must still occur exactly once, or the slice would start at the wrong comment.
    assert body.count(HEAD) == 1 and body.count(NEXT) == 1, (body.count(HEAD), body.count(NEXT))
    return body[body.index(HEAD):body.index(NEXT)]


def _run(tmp_path: Path, status: str, gate_rc: int):
    scripts = tmp_path / "scripts"
    scripts.mkdir(exist_ok=True)
    (tmp_path / "logs").mkdir(exist_ok=True)
    argv_log = tmp_path / "argv.log"
    (scripts / "closure-evidence-gate.py").write_text(
        "import sys\n"
        f"open({str(argv_log)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
        "sys.stdin.read()\n"
        f"sys.exit({gate_rc})\n", encoding="utf-8")
    harness = (
        "set -u\n"
        "_winpath() { printf '%s' \"$1\"; }\n"
        f"SCRIPT_DIR='{scripts.as_posix()}'\n"
        f"CORE_ROOT='{tmp_path.as_posix()}'\n"
        "GOAL_ID=g-999-1\nSOURCE=world\nSUMMARY='a summary'\nOUTCOME_NOTE_FILE=\n"
        "OVERRIDE_CLOSURE_EVIDENCE=\nNOTE_STAGED=0\nNARRATIVE_FILE=\n"
        f"GOAL_STATUS={status}\n"
        "gate_block() {\n" + _block() + "\n    return 0\n}\n"
        "gate_block\necho \"RC=$?\"\n")
    proc = run_bash_text(harness, capture_output=True, text=True, timeout=60)
    argv = argv_log.read_text(encoding="utf-8") if argv_log.exists() else ""
    return proc, argv


@pytest.mark.parametrize("status", ["skipped", "completed"])
def test_a_refusal_from_the_gate_stops_a_skipped_or_completed_close(tmp_path, status):
    proc, argv = _run(tmp_path, status, 3)
    assert "RC=1" in proc.stdout, (proc.stdout, proc.stderr)
    assert f"--status {status}" in argv and "--summary-stdin" in argv
    assert "REFUSED" in proc.stderr


def test_a_pass_from_the_gate_lets_the_skipped_close_go_on(tmp_path):
    proc, argv = _run(tmp_path, "skipped", 0)
    assert "RC=0" in proc.stdout and "--status skipped" in argv


def test_a_blocked_close_does_not_run_the_gate(tmp_path):
    proc, argv = _run(tmp_path, "blocked", 3)
    assert "RC=0" in proc.stdout and argv == ""


def test_the_gate_runs_before_the_status_write():
    body = _do_verify_body()
    assert body.index(HEAD) < body.index(STATUS_WRITE)
