"""The two statusCheckRollup readers fail CLOSED on a running check ().

g-115-14094 fixed product-pr-land.sh, whose red-set / pending-set classifier read a queued or
running CheckRun (empty conclusion) as green, and pinned it. Two other readers answer the same
question and fail closed today with no test saying so, so a refactor to a "red or pending"
blacklist (the shape that caused the defect) would pass every existing test:

  1. world/scripts/gh-actions-fleet-audit.sh  pr_is_green  (Python in a heredoc)
  2. core/scripts/promote-to-upstream.sh      the --jq bad-row count behind PR_BAD

Both are run from THEIR OWN SOURCE, never from a copy (guard-4420): the audit's Python block is
sliced between its own `py -3 - <<'PYEOF'` opener and its `PYEOF` closer and only the
GREEN_CONCLUSIONS assignment and the pr_is_green function are executed from it; the jq program
is lifted out of the script's `--jq '...'` argument and run by the system jq.
"""
import ast
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402

RUNNING = [{"__typename": "CheckRun", "name": "tests", "status": "IN_PROGRESS", "conclusion": ""}]
QUEUED = [{"__typename": "CheckRun", "name": "tests", "status": "QUEUED", "conclusion": None}]
PENDING_CONTEXT = [{"__typename": "StatusContext", "context": "ci", "state": "PENDING"}]
EMPTY = []
ALL_SUCCESS = [
    {"__typename": "CheckRun", "name": "a", "status": "COMPLETED", "conclusion": "SUCCESS"},
    {"__typename": "CheckRun", "name": "b", "status": "COMPLETED", "conclusion": "SUCCESS"},
]
# A green rollup that includes a running row among terminal-green ones: still not green.
GREEN_PLUS_RUNNING = ALL_SUCCESS + RUNNING


def _world_path() -> Path:
    out = subprocess.run(
        [BASH, "-c", f'cd "{PROJECT_ROOT}" && source core/scripts/_paths.sh && echo "$WORLD_PATH"'],
        capture_output=True, text=True, timeout=60).stdout.strip()
    return Path(out) if out else Path("/nonexistent")


def _real_pr_is_green():
    """Return the audit script's own pr_is_green, executed from its own source."""
    script = _world_path() / "scripts" / "gh-actions-fleet-audit.sh"
    if not script.is_file():
        pytest.skip(f"{script} is not present in this deployment")
    text = script.read_text(encoding="utf-8")
    opener = "py -3 - <<'PYEOF'\n"
    assert opener in text, "the audit script's python heredoc opener moved: re-anchor this test"
    body = text.split(opener, 1)[1].split("\nPYEOF\n", 1)[0]
    tree = ast.parse(body)
    wanted = [
        n for n in tree.body
        if (isinstance(n, ast.FunctionDef) and n.name == "pr_is_green")
        or (isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "GREEN_CONCLUSIONS" for t in n.targets))
    ]
    names = sorted(getattr(n, "name", None) or "GREEN_CONCLUSIONS" for n in wanted)
    assert names == ["GREEN_CONCLUSIONS", "pr_is_green"], f"extracted {names}: the real reader was not found"
    ns: dict = {}
    exec(compile(ast.Module(body=wanted, type_ignores=[]), str(script), "exec"), ns)  # noqa: S102
    return ns["pr_is_green"]


def _real_bad_count_jq() -> str:
    script = PROJECT_ROOT / "core" / "scripts" / "promote-to-upstream.sh"
    m = re.search(r"--jq '(\[\.mergeable[^']*)'", script.read_text(encoding="utf-8"))
    assert m, "the --jq expression of promote-to-upstream.sh was not found: re-anchor this test"
    return m.group(1)


def _bad_rows(rollup) -> int:
    if not shutil.which("jq"):
        pytest.skip("jq is not installed")
    payload = json.dumps({"mergeable": "MERGEABLE", "statusCheckRollup": rollup})
    proc = subprocess.run(["jq", "-r", _real_bad_count_jq()], input=payload,
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    mergeable, checks, bad = proc.stdout.strip().split("\x1f")
    assert mergeable == "MERGEABLE" and int(checks) == len(rollup), proc.stdout
    return int(bad)


# --- 1. gh-actions-fleet-audit.sh pr_is_green --------------------------------

def test_audit_pr_is_green_answers_false_on_a_running_check():
    assert _real_pr_is_green()(RUNNING) is False


def test_audit_pr_is_green_answers_false_on_a_queued_check():
    assert _real_pr_is_green()(QUEUED) is False


def test_audit_pr_is_green_answers_false_on_a_pending_status_context():
    assert _real_pr_is_green()(PENDING_CONTEXT) is False


def test_audit_pr_is_green_answers_false_on_an_empty_rollup():
    assert _real_pr_is_green()(EMPTY) is False


def test_audit_pr_is_green_answers_false_when_one_row_still_runs_among_green_ones():
    assert _real_pr_is_green()(GREEN_PLUS_RUNNING) is False


def test_audit_pr_is_green_answers_true_on_an_all_terminal_green_rollup():
    # The positive arm: without it a reader that always answers False would pass the five above.
    assert _real_pr_is_green()(ALL_SUCCESS) is True


# --- 2. promote-to-upstream.sh bad-row count ----------------------------------

def test_promote_bad_count_is_one_for_a_running_check():
    assert _bad_rows(RUNNING) == 1


def test_promote_bad_count_is_one_for_a_queued_check():
    assert _bad_rows(QUEUED) == 1


def test_promote_bad_count_is_one_for_a_pending_status_context():
    assert _bad_rows(PENDING_CONTEXT) == 1


def test_promote_bad_count_is_one_when_one_row_still_runs_among_green_ones():
    assert _bad_rows(GREEN_PLUS_RUNNING) == 1


def test_promote_bad_count_is_zero_for_an_all_success_rollup():
    assert _bad_rows(ALL_SUCCESS) == 0
