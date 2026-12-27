"""iteration-close.sh --phase verify --record-failure (LLM-reduction item 476).

The loop's Phase 5.3 used to end every close with one fixed call the model typed by hand:
`goal-failure-counter.sh record --goal-id {goal.id} --verify-outcome {verify_outcome}
--outcome {deep|routine}`, copying the goal id, the status it had just declared and the
outcome class out of the verify call it had just made. With --record-failure, do_verify
makes that call itself, with the same three values, right after its status write lands.

The contract these tests hold:
  1. Opt-in. Without the flag nothing new runs, so /boot, consolidation and ad-hoc closes
     move no counter they do not move today.
  2. After the status write, never before. A refused close records nothing, so a refusal
     that is fixed and re-run in the same iteration counts once (the landed status), as
     the model's one after-verify call did. The EXIT trap says NOT RECORDED and gives the
     hand call for a goal that is released instead of re-run.
  3. Fail-open, like the counter. A counter that errors, crashes, times out or is missing
     never changes verify's exit code; the close prints NOT RECORDED, the reason and the
     hand call, and prints "recorded" only for a result with no error key.

HOW THESE TESTS RUN THE REAL CODE. As in test_iteration_close_released.py, the real
functions are extracted from iteration-close.sh at test time. The landed/refused tests run
the real slice of do_verify from its IS_RECURRING branch through the record call, under the
file's own `set -euo pipefail`, called as a plain command as the dispatch calls do_verify.
Every script it reaches is a stand-in in a tmp SCRIPT_DIR that appends its argv to one call
log, so "was not called" is an assertion about that log.
"""
import os
import re
import shlex
import sys
from pathlib import Path

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE_SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_script import run_bash_text  # noqa: E402
from test_iteration_close_forward_precondition import _extract  # noqa: E402
from test_post_status_stamps_are_non_fatal import STATUS_WRITE, _do_verify_body  # noqa: E402
from test_recurring_close_no_retrieval_applicable import ALL_PHASES, _drive_wrapper  # noqa: E402

SCRIPT = CORE_SCRIPTS / "iteration-close.sh"
GOAL = "g-476-1"
RECORD = "_record_goal_failure || true"
OK_JSON = ('{"action": "started", "consecutive_goal_failures": 1, '
           '"last_failed_goal_id": "g-476-1", "threshold": 3, "trip": false}')
STUB = (
    "#!/usr/bin/env bash\n"
    'printf "%s\\n" "$(basename "$0") $*" >> "$CALL_LOG"\n'
    'case "$(basename "$0")" in\n'
    '  goal-failure-counter.sh) [[ -n "${CB_OUT:-}" ]] && printf "%s\\n" "$CB_OUT"; exit "${CB_RC:-0}" ;;\n'
    '  aspirations-update-goal.sh) exit "${UG_RC:-0}" ;;\n'
    "esac\n"
    "exit 0\n"
)


def _scripts(tmp_path: Path, *, counter: bool = True) -> Path:
    scripts = tmp_path / "scripts"
    scripts.mkdir(exist_ok=True)
    names = ["aspirations-update-goal.sh", "loop-state-save.sh"]
    if counter:
        names.append("goal-failure-counter.sh")
    for name in names:
        (scripts / name).write_text(STUB, encoding="utf-8")
    return scripts


def _verify_slice() -> str:
    """do_verify from its IS_RECURRING branch through the record after the status write."""
    lines = _do_verify_body().splitlines()
    start = [i for i, ln in enumerate(lines) if ln == '    if [[ "$IS_RECURRING" == "true" ]]; then']
    assert len(start) == 1, start
    end = [i for i, ln in enumerate(lines) if ln == f"    {RECORD}" and i > start[0]]
    assert len(end) == 1, f"expected one record call after the IS_RECURRING branch, found {end}"
    return "\n".join(lines[start[0]:end[0] + 1])


def _released_slice() -> str:
    lines = _do_verify_body().splitlines()
    i = lines.index('    if [[ "$GOAL_STATUS" == "released" ]]; then')
    j = lines.index("    fi", i)
    return "\n".join(lines[i:j + 1])


def _run(tmp_path: Path, body: str, *, status: str = "blocked", flag: bool = True,
         env: "dict | None" = None, counter: bool = True):
    """Run `body` as a function under set -euo pipefail; return (rc, out, err, calls)."""
    scripts = _scripts(tmp_path, counter=counter)
    harness = f"""
set -euo pipefail
SCRIPT_DIR={shlex.quote(scripts.as_posix())}; CORE_ROOT={shlex.quote(tmp_path.as_posix())}
mkdir -p "$CORE_ROOT/scripts"
GOAL_ID="{GOAL}"; GOAL_STATUS="{status}"; SOURCE="world"; OUTCOME="deep"; IS_RECURRING="false"
OVERRIDE_UNCOMMITTED=""; AUTO_OVERRIDE_UNCOMMITTED=""; OVERRIDE_MISSING_ARTIFACT=""
OVERRIDE_RESIDUAL=""; _close_commit_sha=""; OUTCOME_NOTE_FILE=""; NOTE_STAGED=0
DRAIN=""; NARRATIVE_FILE=""; WORLD_DIR=""; RECORD_FAILURE="{'true' if flag else ''}"; _CB_RAN=0
_winpath() {{ printf '%s' "$1"; }}
_write_close_owed_sentinel() {{ :; }}
_record_outside_loop_owed_learning() {{ :; }}
_verify_released() {{ echo "_verify_released" >> "$CALL_LOG"; return "${{REL_RC:-0}}"; }}
{_extract("_write_digest")}
{_extract("_record_goal_failure")}
_body() {{
{body}
}}
_body
echo "BODY-DONE"
"""
    log = tmp_path / "calls.log"
    p = run_bash_text(harness, capture_output=True, text=True, timeout=120,
                      env={**os.environ, "CALL_LOG": log.as_posix(), **(env or {})})
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return p.returncode, p.stdout, p.stderr, calls


def _names(calls):
    return [c.split()[0] for c in calls]


def _counter_calls(calls):
    return [c for c in calls if c.startswith("goal-failure-counter.sh")]


# -- 1. the status write landed, then the counter recorded it ------------------------------

def test_a_landed_status_write_is_recorded_once_with_the_declared_status_and_outcome(tmp_path):
    rc, out, err, calls = _run(tmp_path, _verify_slice(), env={"CB_OUT": OK_JSON})
    assert rc == 0 and "BODY-DONE" in out, (out, err)
    assert _names(calls) == ["aspirations-update-goal.sh", "goal-failure-counter.sh"], calls
    assert _counter_calls(calls) == [
        f"goal-failure-counter.sh record --goal-id {GOAL} --verify-outcome blocked --outcome deep"]
    assert f"[iteration-close] circuit-breaker: recorded {OK_JSON}" in out
    assert "NOT RECORDED" not in out + err


def test_a_completed_close_records_completed(tmp_path):
    rc, out, _, calls = _run(tmp_path, _verify_slice(), status="completed", env={"CB_OUT": OK_JSON})
    assert rc == 0
    assert _counter_calls(calls) == [
        f"goal-failure-counter.sh record --goal-id {GOAL} --verify-outcome completed --outcome deep"]
    assert "circuit-breaker: recorded" in out


def test_a_released_close_records_after_the_release_lands(tmp_path):
    rc, out, _, calls = _run(tmp_path, _released_slice(), status="released", env={"CB_OUT": OK_JSON})
    assert rc == 0
    assert _names(calls) == ["_verify_released", "goal-failure-counter.sh"], calls
    assert "--verify-outcome released" in _counter_calls(calls)[0]
    assert "circuit-breaker: recorded" in out


# -- 2. a refused close records nothing ----------------------------------------------------

def test_a_refused_status_write_records_nothing_and_keeps_its_rc(tmp_path):
    rc, out, err, calls = _run(tmp_path, _verify_slice(), env={"UG_RC": "1", "CB_OUT": OK_JSON})
    assert rc == 1, (out, err)
    assert "BODY-DONE" not in out
    assert _names(calls) == ["aspirations-update-goal.sh"], calls
    assert "circuit-breaker" not in out


def test_a_refused_release_records_nothing(tmp_path):
    rc, out, _, calls = _run(tmp_path, _released_slice(), status="released",
                             env={"REL_RC": "2", "CB_OUT": OK_JSON})
    assert rc == 2
    assert _names(calls) == ["_verify_released"], calls
    assert "circuit-breaker" not in out


def test_a_refused_then_fixed_close_records_once(tmp_path):
    """The re-run in the same iteration counts the landed status once, as the model's one
    after-verify call did; the refusal before it added nothing."""
    _run(tmp_path, _verify_slice(), env={"UG_RC": "1", "CB_OUT": OK_JSON})
    rc, _, _, calls = _run(tmp_path, _verify_slice(), env={"CB_OUT": OK_JSON})
    assert rc == 0
    assert len(_counter_calls(calls)) == 1, calls


def test_every_record_call_in_do_verify_sits_after_its_status_write():
    body = _do_verify_body()
    assert body.count(RECORD) == 2, "expected the released branch's record and the one after the status write"
    first, second = body.find(RECORD), body.rfind(RECORD)
    released = body.find("_verify_released || exit $?")
    assert released != -1 and released < first < body.find("return 0", released), (
        "the released branch must record after _verify_released succeeds and before it returns")
    for write in (STATUS_WRITE, 'bash "$SCRIPT_DIR/aspirations-complete-by.sh"'):
        at = body.find(write)
        assert at != -1, f"{write!r} vanished from do_verify; update this pin"
        assert at < second, f"the record must follow {write!r}"
    for gate in ("pending-deploys-gate.sh", "domain-suite-gate.py", "closure-evidence-gate.py"):
        at = body.find(gate)
        assert at != -1, f"{gate!r} vanished from do_verify; update this pin"
        assert at < second, f"a refusal at {gate!r} must come before the record"


# -- 3. a failing counter never changes the close -------------------------------------------

def test_a_counter_error_prints_not_recorded_and_the_hand_call(tmp_path):
    rc, out, _, _ = _run(tmp_path, _verify_slice(),
                         env={"CB_OUT": '{"error": "no working memory at /x", "trip": false}'})
    assert rc == 0 and "BODY-DONE" in out
    assert "circuit-breaker: NOT RECORDED (counter error: no working memory at /x)" in out
    assert (f"Run by hand: bash core/scripts/goal-failure-counter.sh record --goal-id {GOAL} "
            "--verify-outcome blocked --outcome deep") in out
    assert "circuit-breaker: recorded" not in out


def test_a_crashing_counter_leaves_the_close_rc_unchanged(tmp_path):
    rc, out, _, calls = _run(tmp_path, _verify_slice(), env={"CB_RC": "3"})
    assert rc == 0 and "BODY-DONE" in out
    assert len(_counter_calls(calls)) == 1
    assert "circuit-breaker: NOT RECORDED (counter exited rc=3)" in out
    assert "circuit-breaker: recorded" not in out


def test_a_missing_counter_leaves_the_close_rc_unchanged(tmp_path):
    rc, out, _, _ = _run(tmp_path, _verify_slice(), counter=False)
    assert rc == 0 and "BODY-DONE" in out
    assert re.search(r"circuit-breaker: NOT RECORDED \(counter exited rc=\d+\)", out), out
    assert "circuit-breaker: recorded" not in out


def test_unreadable_counter_output_is_not_reported_as_recorded(tmp_path):
    rc, out, _, _ = _run(tmp_path, _verify_slice(), env={"CB_OUT": "Traceback: boom"})
    assert rc == 0
    assert "circuit-breaker: NOT RECORDED (counter printed no result: Traceback: boom)" in out
    assert "circuit-breaker: recorded" not in out


# -- 4. without the flag nothing new runs ----------------------------------------------------

def test_without_the_flag_no_counter_call_and_no_line(tmp_path):
    rc, out, err, calls = _run(tmp_path, _verify_slice(), flag=False, env={"CB_OUT": OK_JSON})
    assert rc == 0
    assert _names(calls) == ["aspirations-update-goal.sh"], calls
    assert "circuit-breaker" not in out + err


def test_without_the_flag_a_released_close_makes_no_counter_call(tmp_path):
    rc, _, _, calls = _run(tmp_path, _released_slice(), status="released", flag=False)
    assert rc == 0
    assert _names(calls) == ["_verify_released"], calls


def test_the_parser_accepts_the_flag_as_a_bare_switch():
    src = SCRIPT.read_text(encoding="utf-8")
    block = re.search(r"^while \[\[ \$# -gt 0 \]\]; do$.*?^done$", src, re.M | re.S).group(0)
    assert '        --record-failure) RECORD_FAILURE="true"; shift ;;' in block


# -- 5. the EXIT trap on a refused close ------------------------------------------------------

def _trap(tmp_path, *, flag: bool, ran: int):
    harness = f"""
set -uo pipefail
GOAL_ID="{GOAL}"; GOAL_STATUS="blocked"; SOURCE="world"; OUTCOME="deep"; SUMMARY="s"
OVERRIDE_UNCOMMITTED=""; OVERRIDE_MISSING_ARTIFACT=""; OVERRIDE_DOMAIN_SUITE=""
OVERRIDE_CLOSURE_EVIDENCE=""; OUTCOME_NOTE_FILE=""; _CURRENT_PHASE="verify"
RECORD_FAILURE="{'true' if flag else ''}"; _CB_RAN={ran}
_probe_goal_status() {{ printf '%s' "pending"; }}
{_extract("_print_recovery_instructions")}
_print_recovery_instructions 1
exit 0
"""
    return run_bash_text(harness, capture_output=True, text=True, timeout=120).stderr


def test_trap_on_a_refused_close_says_not_recorded_and_keeps_the_flag_on_the_retry(tmp_path):
    err = _trap(tmp_path, flag=True, ran=0)
    assert "circuit-breaker: NOT RECORDED (verify exited rc=1 before the counter ran)" in err
    assert ("If you release this goal instead of re-running the close, run by hand: "
            f"bash core/scripts/goal-failure-counter.sh record --goal-id {GOAL}") in err
    retry = next(ln for ln in err.splitlines() if "Retry: bash core/scripts/iteration-close.sh" in ln)
    assert retry.rstrip().endswith("--record-failure"), retry


def test_trap_is_silent_about_the_counter_once_it_ran_or_without_the_flag(tmp_path):
    for flag, ran in ((True, 1), (False, 0)):
        err = _trap(tmp_path, flag=flag, ran=ran)
        assert "circuit-breaker" not in err, (flag, ran, err)
        assert "Retry: bash core/scripts/iteration-close.sh" in err
    assert "--record-failure" not in _trap(tmp_path, flag=False, ran=0)


# -- 6. recurring-close.sh forwards the flag to verify only -----------------------------------

def test_recurring_close_forwards_the_flag_to_verify_only(tmp_path):
    calls = _drive_wrapper(tmp_path, "--record-failure")
    assert set(calls) == ALL_PHASES, sorted(calls)
    assert calls["verify"].count("--record-failure") == 1, calls["verify"]
    for phase in ALL_PHASES - {"verify"}:
        assert "--record-failure" not in calls[phase], (phase, calls[phase])


def test_recurring_close_without_the_flag_forwards_nothing(tmp_path):
    calls = _drive_wrapper(tmp_path)
    assert all("--record-failure" not in argv for argv in calls.values()), calls
