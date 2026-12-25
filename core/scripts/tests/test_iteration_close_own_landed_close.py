""": iteration-close --phase verify does not run a close this session already landed.

_refuse_completed_elsewhere lets a goal completed by THIS session through (a half-run close is
retried), so a Body that re-selected its finished unit re-ran every gate and re-posted
'Completed:' each time. `_refuse_own_landed_close` refuses when the record is completed by this
sid AND carries outcome_class (the stamp a half-run close lacks). Same harness as
test_iteration_close_completed_elsewhere.py: the real functions are extracted and sourced, the
real goal-store-resolve.py runs, only the store read is faked.
"""
import sys
from datetime import datetime, timedelta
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
    board-post.sh and an execution-diary.sh that record each call. Nothing reaches a live store or
    the board. The diary stub is load-bearing: reached through a symlink, the real writer resolved the
    real repo and wrote the close's phase markers into the running agent's live diary (g-378-19261)."""
    import os
    import shutil
    core = Path(__file__).resolve().parents[1]
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for f in core.iterdir():
        if f.is_file() and f.name not in {"iteration-close.sh", "aspirations-query.sh", "board-post.sh",
                                          "execution-diary.sh", "goal-store-resolve.py", "_runtime_bash.py"}:
            try:
                os.symlink(f, scripts / f.name)
            except OSError:  # Windows without the symlink privilege (WinError 1314): a copy finds its siblings in this tree
                shutil.copy(f, scripts / f.name)
    for name in ("iteration-close.sh", "goal-store-resolve.py", "_runtime_bash.py"):
        shutil.copy(core / name, scripts / name)
    (tmp_path / "reply.json").write_text(__import__("json").dumps(reply), encoding="utf-8")
    (scripts / "aspirations-query.sh").write_text(
        '#!/usr/bin/env bash\ncat "$(dirname "$0")/../reply.json"\n', encoding="utf-8")
    (scripts / "board-post.sh").write_text(
        '#!/usr/bin/env bash\necho "$*" >> "$(dirname "$0")/../board-posts"\ncat > /dev/null\n', encoding="utf-8")
    (scripts / "execution-diary.sh").write_text(
        '#!/usr/bin/env bash\necho "$*" >> "$(dirname "$0")/../diary-calls"\n', encoding="utf-8")
    return scripts


def _assert_markers_reached_the_stub(tmp_path):
    """The close's phase markers went to the recording stub: the real writer was never reached."""
    assert (tmp_path / "diary-calls").exists(), "no diary call reached the stub: the real writer ran"
    calls = (tmp_path / "diary-calls").read_text(encoding="utf-8").splitlines()
    assert f"phase-start phase-5-verify --goal {G369}" in calls, calls
    assert f"phase-end phase-5-verify --goal {G369}" in calls, calls


def _close(scripts, sid):
    import os
    import subprocess
    from _runtime_bash import bash_cmd
    env = dict(os.environ, MIND_SID=sid, STORAGE_BACKEND="local")
    env.setdefault("MIND_AGENT", "alpha")  # the close refuses an unbound session before anything else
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
    _assert_markers_reached_the_stub(tmp_path)



# ---------------------------------------------- a RECURRING goal this session already closed ()
#
# A recurring goal reads pending again after its close, so the completed-by-self reading above never
# saw it and a second "--phase verify" reached complete-by: achievedCount, currentStreak and
# lastAchievedAt advanced again for one pass (offline at origin/main: 2 -> 3 on recurring-close.sh,
# 3 -> 4 on the verify after it). With no claim time known the resolver answers from the record
# (repeat_close); the guard turns that answer into the same refusal, in its own words.

def _repeat(**over):
    """A recurring goal as it reads a minute after THIS session's close landed: claim popped, status
    pending, the closer and the outcome class stamped, lastAchievedAt inside the interval."""
    row = _g369(status="pending", recurring=True, interval_hours=6, outcome_class="routine",
                lastAchievedAt=(datetime.now() - timedelta(minutes=1)).isoformat(timespec="seconds"))
    row.pop("completed_at", None)
    row.update(over)
    return row


def test_a_recurring_goal_this_session_just_closed_is_refused_with_its_own_message(tmp_path):
    p = _run(tmp_path, [_repeat()])
    assert "REFUSE_RC=1" in p.stdout, p.stdout + p.stderr
    assert f"{G369} is a RECURRING goal this session already closed" in p.stderr
    assert "inside its 6.0 h interval) and nothing has claimed it since" in p.stderr
    assert "achievedCount, currentStreak and lastAchievedAt did not move" in p.stderr
    assert "Nothing to retry or revert" in p.stderr and "Revert (mark pending)" not in p.stderr


@pytest.mark.parametrize("over", [
    {"status": "in-progress", "claimed_by": "alpha", "claimed_by_sid": COMPLETER,
     "claimed_at": lambda: (datetime.now() - timedelta(seconds=30)).isoformat(timespec="seconds")},
    {"outcome_class": None},
    {"completed_by_sid": TAKER_ENV},
    {"lastAchievedAt": (datetime.now() - timedelta(hours=7)).isoformat(timespec="seconds")},
    {"recurring": False},
], ids=["claimed-first", "half-run-close", "another-sessions-close", "interval-elapsed", "not-recurring"])
def test_a_recurring_goal_that_is_not_a_repeat_of_this_sessions_close_passes_the_guard(tmp_path, over):
    """Each row removes one mark of a repeat. A new occurrence is claimed first; a half-run close has
    no outcome_class and stays retryable; another session's close is that session's; after the
    interval the selector would offer the goal again.

    claimed_at is a callable so it is read when the test RUNS, beside the lastAchievedAt _repeat() stamps:
    read at collection, a run that took over 30 s to reach this row put the claim BEFORE the close and
    the guard refused it (g-115-15999)."""
    over = {k: v() if callable(v) else v for k, v in over.items()}
    p = _run(tmp_path, [_repeat(**over)])
    assert "REFUSE_RC=0" in p.stdout, p.stdout + p.stderr


def test_the_real_close_run_a_second_time_on_a_recurring_goal_exits_3_and_calls_no_writer(tmp_path):
    """End to end: the real script, a recurring record this session already closed. rc 3, the
    recurring wording, and neither counter writer was reached (recorders stand in for both)."""
    scripts = _real_script_tree(tmp_path, [_repeat(executed_by_sid=COMPLETER)])
    for name in ("aspirations-complete-by.sh", "aspirations-update-goal.sh"):
        (scripts / name).unlink()
        (scripts / name).write_text(
            '#!/usr/bin/env bash\necho "$(basename "$0") $*" >> "$(dirname "$0")/../writer-calls"\n', encoding="utf-8")
    p = _close(scripts, COMPLETER_ENV)
    assert p.returncode == 3, p.stdout + p.stderr
    assert f"{G369} is a RECURRING goal this session already closed" in p.stderr
    assert "Select the next goal" in p.stderr
    assert not (tmp_path / "board-posts").exists()
    assert not (tmp_path / "writer-calls").exists(), (tmp_path / "writer-calls").read_text()
    _assert_markers_reached_the_stub(tmp_path)
