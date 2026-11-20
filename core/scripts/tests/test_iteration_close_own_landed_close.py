""": iteration-close --phase verify does not run a close this session already landed.

_refuse_completed_elsewhere lets a goal completed by THIS session through (a half-run close is
retried), so a Body that re-selected its finished unit re-ran every gate and re-posted
'Completed:' each time. `_refuse_own_landed_close` refuses when the record is completed by this
sid AND carries outcome_class (the stamp a half-run close lacks). Same harness as
test_iteration_close_completed_elsewhere.py: the real functions are extracted and sourced, the
real goal-store-resolve.py runs, only the store read is faked.
"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_script import run_bash_text  # noqa: E402
from test_iteration_close_completed_elsewhere import (  # noqa: E402
    COMPLETER, COMPLETER_ENV, G369, TAKER_ENV, _g369, _scripts)
from test_iteration_close_forward_precondition import _extract  # noqa: E402

CHECK = "_refuse_own_landed_close"
RECOVERY = "_print_recovery_instructions"


def _run(tmp_path, reply, *, sid=COMPLETER_ENV, drain="", status="completed", helper="real"):
    scripts = _scripts(tmp_path, reply, 0, helper)
    harness = f"""
set -uo pipefail
SCRIPT_DIR="{scripts.as_posix()}"
GOAL_ID="{G369}"; GOAL_STATUS="{status}"; SOURCE="world"; OUTCOME="deep"
DRAIN="{drain}"; MIND_SID="{sid}"
SUMMARY=""; OVERRIDE_UNCOMMITTED=""; OVERRIDE_MISSING_ARTIFACT=""; OVERRIDE_DOMAIN_SUITE=""
OVERRIDE_CLOSURE_EVIDENCE=""; OUTCOME_NOTE_FILE=""; _CURRENT_PHASE="verify"
_probe_goal_status() {{ printf '%s' "completed"; }}
{_extract("_winpath")}
{_extract(CHECK)}
{_extract(RECOVERY)}
rc=0; {CHECK} || rc=$?
echo "REFUSE_RC=$rc"
[[ $rc -ne 0 ]] && {RECOVERY} 3
exit 0
"""
    return run_bash_text(harness, capture_output=True, text=True, timeout=120)


def test_a_fully_landed_own_close_is_refused_with_nothing_posted(tmp_path):
    p = _run(tmp_path, [_g369(outcome_class="deep")])
    assert "REFUSE_RC=1" in p.stdout, p.stdout + p.stderr
    assert f"{G369} is already closed by this session" in p.stderr
    assert "Nothing to retry or revert" in p.stderr
    assert "Revert (mark pending)" not in p.stderr


def test_a_half_run_own_close_without_outcome_class_still_reruns(tmp_path):
    p = _run(tmp_path, [_g369()])
    assert "REFUSE_RC=0" in p.stdout, p.stdout + p.stderr


def test_a_close_completed_by_another_session_is_not_this_guards_business(tmp_path):
    p = _run(tmp_path, [_g369(outcome_class="deep")], sid=TAKER_ENV)
    assert "REFUSE_RC=0" in p.stdout, p.stdout + p.stderr


@pytest.mark.parametrize("kw", [{"drain": "1"}, {"status": "blocked"}, {"helper": None}])
def test_drain_other_status_and_missing_helper_pass(tmp_path, kw):
    p = _run(tmp_path, [_g369(outcome_class="deep")], **kw)
    assert "REFUSE_RC=0" in p.stdout, p.stdout + p.stderr


def test_do_verify_calls_the_guard_after_the_elsewhere_gate_and_exits_3():
    src = (Path(__file__).resolve().parents[1] / "iteration-close.sh").read_text(encoding="utf-8")
    a = src.index("_refuse_completed_elsewhere || exit 2")
    b = src.index("_refuse_own_landed_close || exit 3")
    assert a < b < src.index('if [[ "$GOAL_STATUS" == "released" ]]; then\n        _verify_released')


def _real_script_tree(tmp_path, reply):
    """A scripts dir whose iteration-close.sh is the REAL file, run as a process. Every sibling is a
    symlink to core/scripts except the helper (copied: it resolves its own dir, and a symlink would
    send it back to the real aspirations-query.sh), a stand-in query returning `reply`, and a
    board-post.sh that records each call. Nothing reaches a live store or the board."""
    import os
    import shutil
    core = Path(__file__).resolve().parents[1]
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for f in core.iterdir():
        if f.is_file() and f.name not in {"iteration-close.sh", "aspirations-query.sh", "board-post.sh",
                                          "goal-store-resolve.py", "_runtime_bash.py"}:
            os.symlink(f, scripts / f.name)
    for name in ("iteration-close.sh", "goal-store-resolve.py", "_runtime_bash.py"):
        shutil.copy(core / name, scripts / name)
    (tmp_path / "reply.json").write_text(__import__("json").dumps(reply), encoding="utf-8")
    (scripts / "aspirations-query.sh").write_text(
        '#!/usr/bin/env bash\ncat "$(dirname "$0")/../reply.json"\n', encoding="utf-8")
    (scripts / "board-post.sh").write_text(
        '#!/usr/bin/env bash\necho "$*" >> "$(dirname "$0")/../board-posts"\ncat > /dev/null\n', encoding="utf-8")
    return scripts


def _close(scripts, sid):
    import os
    import subprocess
    from _runtime_bash import bash_cmd
    env = dict(os.environ, MIND_SID=sid, STORAGE_BACKEND="local")
    return subprocess.run(
        bash_cmd(scripts / "iteration-close.sh", "--phase", "verify", "--goal", G369, "--status", "completed",
                 "--source", "world", "--outcome", "deep", "--summary", "x"),
        capture_output=True, text=True, timeout=100, env=env)


def test_the_real_close_run_a_second_time_exits_3_and_posts_nothing(tmp_path):
    """End to end ( outcome 1, second-run half): the real script, a record this session
    already completed with outcome_class stamped. rc 3, the select-the-next-goal line, and the
    recording board-post.sh was never called."""
    scripts = _real_script_tree(tmp_path, [_g369(outcome_class="deep", executed_by_sid=COMPLETER)])
    p = _close(scripts, COMPLETER_ENV)
    assert p.returncode == 3, p.stdout + p.stderr
    assert f"{G369} is already closed by this session" in p.stderr
    assert "Select the next goal" in p.stderr
    assert not (tmp_path / "board-posts").exists()
