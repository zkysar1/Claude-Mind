""": iteration-close --phase verify --status released.

A unit that did not finish, on a goal that is still valid, had no honest verify status.
completed is false, skipped is TERMINAL (zeta's close stamped completed_at and made the
goal unselectable, burying 11,385 chars of evidence), blocked needs a blocker, and a bare
release left the close bookkeeping unrun (alpha, g-115-9937: the utilization repair that
only do_state_update ran never fired). `_verify_released` is the short path do_verify takes
for it: append the summary to outcome_note, release the claim, read the record back, run
the utilization repair, leave a diary line, print what to run next.

HOW THESE TESTS RUN THE REAL CODE. As in test_iteration_close_completed_elsewhere.py, the
behavioural tests extract the real function from iteration-close.sh at test time and source
it. Every script it calls is a stand-in in a tmp SCRIPT_DIR that appends its argv to ONE
call log, so the tests can assert both what was called and what was NOT: a close that
reached any status writer would show up in that log. The last tests pin the wiring the
extraction cannot see (the hook position inside do_verify) and the recovery trap.
The harness sets SUMMARY itself, so it never runs the --summary-file read: the CRLF case
for that read is in test_verify_summary_to_outcome_note.py (g-115-13733). summary.txt is
written as bytes so that Windows feeds these tests the bytes Linux does.

MUTATION PROOF (guard-4166), measured 2026-10-28, 9 mutants, 9 killed, each by the tests named
and the unmutated file green first:
  - hook removed from do_verify          -> only test_do_verify_hook_*
  - read-back check disabled             -> only test_readback_*
  - release moved before the note append -> the order-dependent tests (6)
  - terminal-status refusal removed      -> only test_refuses_a_goal_that_is_not_open (6 params)
  - utilization repair removed           -> test_runs_the_utilization_repair and the omnibus test
  - a status writer leaks in             -> only the omnibus test (the call log)
  - reason kind dropped / marker made constant -> the reason test / the marker tests
  - trap branch disabled                 -> only the released trap test; the blocked control
                                            stays green, so it is not a fixed-text trap
"""
import re
import subprocess
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE_SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _runtime_bash import BASH  # noqa: E402
from _bash_script import run_bash_text  # noqa: E402
from test_iteration_close_forward_precondition import _extract  # noqa: E402
from test_post_status_stamps_are_non_fatal import STATUS_WRITE, _do_verify_body  # noqa: E402

FUNC = "_verify_released"
TRAP = "_print_recovery_instructions"
GOAL = "g-999-1"
OPEN_CLAIMED = "in-progress\tfalse\ttrue"
RETURNED = "pending\tfalse\tfalse"
SUMMARY = "Measured the premise: the mechanism is falsified, so no fix was written.\n\nSecond paragraph with the evidence."

# Every script _verify_released may call, plus the writers a COMPLETION would reach. All of
# them record to one call log, so "was not called" is an assertion about the log.
STUBS = ("goal-field-append.sh", "aspirations-release.sh", "execution-diary.sh",
         "aspirations-update-goal.sh", "aspirations-complete-by.sh",
         "closure-evidence-write.sh", "team-state-clear-in-flight.sh")


def _scripts(tmp_path: Path, rcs: dict) -> Path:
    scripts = tmp_path / "scripts"
    scripts.mkdir(exist_ok=True)
    for name in STUBS:
        (scripts / name).write_text(
            "#!/usr/bin/env bash\n"
            f'd="{tmp_path.as_posix()}"\n'
            'name="$(basename "$0")"\n'
            'printf "%s\\n" "$name $*" >> "$d/calls.log"\n'
            'if [[ "$*" == *--value-stdin* || "$name" == execution-diary.sh ]]; then cat > "$d/$name.stdin"; fi\n'
            f'exit {int(rcs.get(name, 0))}\n',
            encoding="utf-8",
        )
    return scripts


def _run(tmp_path: Path, *, summary: str = SUMMARY, pre: str = OPEN_CLAIMED, post: str = RETURNED,
         rcs: "dict | None" = None, role: str = "", outcome: str = "deep", cwd=None, env=None):
    """Source the real function with the record probe stubbed; return (rc, out, err, calls)."""
    scripts = _scripts(tmp_path, rcs or {})
    (tmp_path / "summary.txt").write_bytes(summary.encode("utf-8"))
    (tmp_path / "pre.txt").write_text(pre, encoding="utf-8")
    (tmp_path / "post.txt").write_text(post, encoding="utf-8")
    t = tmp_path.as_posix()
    harness = f"""
set -uo pipefail
SCRIPT_DIR="{scripts.as_posix()}"
GOAL_ID="{GOAL}"; GOAL_STATUS="released"; SOURCE="world"; OUTCOME="{outcome}"
SUMMARY="$(cat "{t}/summary.txt")"; BODY_ROLE="{role}"
_probe_goal_record() {{
    local n; n="$(cat "{t}/probe-n" 2>/dev/null || echo 0)"; n=$((n + 1)); echo "$n" > "{t}/probe-n"
    if [[ "$n" -eq 1 ]]; then printf '%s' "$(cat "{t}/pre.txt")"; else printf '%s' "$(cat "{t}/post.txt")"; fi
}}
_repair_utilization_pending() {{ echo "repair" >> "{t}/calls.log"; }}
_checkpoint_refresh() {{ echo "checkpoint $*" >> "{t}/calls.log"; }}
{_extract(FUNC)}
{FUNC}; echo "RC=$?"
"""
    p = subprocess.run([BASH, "-c", harness], capture_output=True, text=True, timeout=120, cwd=cwd, env=env)
    m = re.search(r"RC=(\d+)\s*$", p.stdout)
    assert m, f"harness did not reach its RC line:\n{p.stdout}\n{p.stderr}"
    log = tmp_path / "calls.log"
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return int(m.group(1)), p.stdout, p.stderr, calls


def _names(calls):
    return [c.split()[0] for c in calls]


def test_released_close_appends_the_note_then_releases_and_writes_no_status(tmp_path):
    rc, out, err, calls = _run(tmp_path)
    assert rc == 0, (out, err)
    # Exactly these, in this order. A close that reached ANY status writer (update-goal,
    # complete-by, the closure-evidence writer) or the in_flight clear would add a name here.
    # Not "checkpoint": the release has just cleared the iteration checkpoint (), so
    # a refresh would find none and only print the misleading MISSING-checkpoint warning
    # (guard-6753). The stub below records a refresh, so a re-added call adds that name.
    assert _names(calls) == ["goal-field-append.sh", "aspirations-release.sh", "repair",
                             "execution-diary.sh"], calls
    assert f"released: {GOAL} is back in the pool" in out
    assert "NEXT (released)" in out and "SKIP state-update and learning-gate" in out
    assert err == "", err


def test_note_is_appended_before_the_release(tmp_path):
    rc, _, _, calls = _run(tmp_path)
    assert rc == 0
    names = _names(calls)
    assert names.index("goal-field-append.sh") < names.index("aspirations-release.sh")


def test_the_note_is_the_whole_summary_under_a_text_derived_marker(tmp_path):
    rc, _, _, calls = _run(tmp_path)
    assert rc == 0
    append = calls[0].split()
    assert append[1:] == ["--source", "world", GOAL, "outcome_note", append[5], "--value-stdin"]
    assert re.fullmatch(r"released-[0-9a-f]{12}", append[5]), append[5]
    # stdin is the WHOLE summary, both paragraphs, not the first line.
    assert (tmp_path / "goal-field-append.sh.stdin").read_text(encoding="utf-8") == SUMMARY


def test_marker_is_stable_for_a_retry_and_differs_for_a_different_text(tmp_path):
    markers = []
    for i, text in enumerate((SUMMARY, SUMMARY, SUMMARY + " and a new finding")):
        d = tmp_path / f"run{i}"
        d.mkdir()
        rc, _, _, calls = _run(d, summary=text)
        assert rc == 0
        markers.append(calls[0].split()[5])
    assert markers[0] == markers[1], "a retry must reuse the marker or it appends the note twice"
    assert markers[0] != markers[2], "a second unit's different note must not be skipped as already appended"


def test_the_release_reason_is_the_first_line_typed_other(tmp_path):
    rc, _, _, calls = _run(tmp_path)
    assert rc == 0
    release = next(c for c in calls if c.startswith("aspirations-release.sh"))
    first = SUMMARY.splitlines()[0]
    assert release == f"aspirations-release.sh {GOAL} --source world --reason {first} --reason-kind other"
    assert "Second paragraph" not in release


def test_a_long_first_line_is_cut_and_says_where_the_rest_lives(tmp_path):
    rc, _, _, calls = _run(tmp_path, summary="x" * 900 + "\nrest")
    assert rc == 0
    release = next(c for c in calls if c.startswith("aspirations-release.sh"))
    reason = release.split(" --reason ", 1)[1].split(" --reason-kind ", 1)[0]
    assert reason.startswith("x" * 400) and "x" * 401 not in reason
    assert "the full note is in outcome_note" in reason


def test_runs_the_utilization_repair_that_only_state_update_ran(tmp_path):
    rc, _, _, calls = _run(tmp_path)
    assert rc == 0
    assert calls.count("repair") == 1


def test_leaves_a_decision_line_in_the_diary(tmp_path):
    import json
    rc, _, _, _ = _run(tmp_path)
    assert rc == 0
    entry = json.loads((tmp_path / "execution-diary.sh.stdin").read_text(encoding="utf-8"))
    assert entry["entry_type"] == "decision" and entry["goal_id"] == GOAL
    assert entry["content"] == "released, not closed: " + SUMMARY.splitlines()[0]


def test_refuses_without_a_summary_and_writes_nothing(tmp_path):
    rc, _, err, calls = _run(tmp_path, summary="")
    assert rc == 2
    assert "needs --summary" in err
    assert calls == []


@pytest.mark.parametrize("live", ["completed", "skipped", "blocked", "candidate", "expired", "superseded"])
def test_refuses_a_goal_that_is_not_open(tmp_path, live):
    rc, _, err, calls = _run(tmp_path, pre=f"{live}\tfalse\tfalse")
    assert rc == 2
    assert f"status={live}" in err and "Nothing was written" in err
    assert calls == []


@pytest.mark.parametrize("live", ["pending", "in-progress"])
def test_an_open_goal_is_released(tmp_path, live):
    # The control for the refusal test above: the same call on an open goal DOES go through,
    # so the refusal is not a harness that refuses everything.
    rc, _, _, calls = _run(tmp_path, pre=f"{live}\tfalse\ttrue")
    assert rc == 0
    assert "aspirations-release.sh" in _names(calls)


def test_an_unreadable_record_proceeds_and_says_it_could_not_read_back(tmp_path):
    rc, _, err, calls = _run(tmp_path, pre="", post="")
    assert rc == 0
    assert "aspirations-release.sh" in _names(calls)
    assert "could not read" in err and "asserting neither direction" in err


def test_a_failed_note_append_stops_before_the_release(tmp_path):
    rc, _, err, calls = _run(tmp_path, rcs={"goal-field-append.sh": 1})
    assert rc == 1
    assert "aspirations-release.sh" not in _names(calls)
    assert "claim was NOT released" in err


def test_a_failed_release_is_reported_with_the_note_already_written(tmp_path):
    rc, _, err, calls = _run(tmp_path, rcs={"aspirations-release.sh": 1})
    assert rc == 1
    assert _names(calls) == ["goal-field-append.sh", "aspirations-release.sh"]
    assert "claim may still be held" in err and "note is already on the record" in err


@pytest.mark.parametrize("post", ["pending\tfalse\ttrue", "in-progress\tfalse\tfalse"])
def test_readback_fails_when_the_goal_is_still_claimed_or_not_pending(tmp_path, post):
    rc, out, err, calls = _run(tmp_path, post=post)
    assert rc == 1
    assert "did not land" in err
    assert "NEXT" not in out and "repair" not in calls


def test_a_worker_body_is_not_sent_to_the_reducers_next_steps(tmp_path):
    rc, out, _, _ = _run(tmp_path, role="worker")
    assert rc == 0
    assert "NEXT (worker Body)" in out and "worker-loop Phase 5" in out
    assert "NEXT (released)" not in out


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def _carrier_clone(tmp_path):
    """A clone whose HEAD was published to origin's carrier ref only, as iteration-push.sh does: the push writes
    the remote ref, and the clone holds no local copy of it."""
    origin, work = tmp_path / "origin.git", tmp_path / "work"
    _git(tmp_path, "init", "-q", "--bare", str(origin))
    _git(tmp_path, "clone", "-q", str(origin), str(work))
    for name in ("one", "two"):
        (work / name).write_text(name, encoding="utf-8")
        _git(work, "add", name)
        _git(work, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", name)
        _git(work, "push", "-q", "origin", "HEAD:refs/workers/alpha/sid-1")
        if name == "one":  # a consumer's fetch left a local copy, now one commit stale
            _git(work, "fetch", "-q", "origin", "+refs/workers/*:refs/workers/*")
    return work


def test_a_published_carrier_is_read_from_origin_and_reports_no_failure(tmp_path):
    """The publish writes origin's ref only (iteration-push.sh: verify with git ls-remote, ). The check
    read the local ref instead: "no carrier ref exists" after every publish, or "HEAD is ahead" from a stale local
    copy (finding of 2026-12-16, the released-close carrier check reports a failed publish on every success)."""
    import os
    (tmp_path / "repo").mkdir()
    work = _carrier_clone(tmp_path / "repo")
    env = dict(os.environ, AGENT="alpha", MIND_AGENT="alpha", MIND_SID="sid-1")  # AGENT as the script sets it
    rc, out, _, _ = _run(tmp_path, role="worker", cwd=work, env=env)
    assert rc == 0 and "publish may have failed" not in out, out
    (work / "three").write_text("3", encoding="utf-8")
    _git(work, "add", "three")
    _git(work, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "three")
    (tmp_path / "probe-n").unlink()
    rc, out, _, _ = _run(tmp_path, role="worker", cwd=work, env=env)
    assert rc == 0 and "is ahead of carrier ref" in out, "control: a commit the publish did not carry"


# ── wiring the extraction cannot see ──────────────────────────────────────────────────────


def test_do_verify_hook_runs_before_every_gate_and_before_the_status_write():
    body = _do_verify_body()
    hook = body.find('[[ "$GOAL_STATUS" == "released" ]]')
    assert hook != -1, "do_verify no longer branches on --status released"
    assert "_verify_released || exit $?" in body[hook:hook + 200]
    assert body.find("_refuse_completed_elsewhere || exit 2") < hook, "the refusal of an elsewhere-completed goal must run first"
    for later in ("pending-deploys-gate.sh", "domain-suite-gate.py", "closure-evidence-gate.py", STATUS_WRITE):
        at = body.find(later)
        assert at != -1, f"{later!r} vanished from do_verify; update this pin"
        assert hook < at, f"the released branch must precede {later!r}"


def _trap(tmp_path, status):
    probe = tmp_path / "probe-called"
    harness = f"""
set -uo pipefail
GOAL_ID="{GOAL}"; GOAL_STATUS="{status}"; SOURCE="world"; OUTCOME="deep"; SUMMARY="s"
OVERRIDE_UNCOMMITTED=""; OVERRIDE_MISSING_ARTIFACT=""; OVERRIDE_DOMAIN_SUITE=""
OVERRIDE_CLOSURE_EVIDENCE=""; OUTCOME_NOTE_FILE=""; _CURRENT_PHASE="verify"
_probe_goal_status() {{ touch "{probe.as_posix()}"; printf '%s' "pending"; }}
{_extract(TRAP)}
{TRAP} 2
exit 0
"""
    # From a file: this harness runs about 15 KB, over the 8,186 characters a Windows
    # `bash -c` argument can carry ().
    p = run_bash_text(harness, capture_output=True, text=True, timeout=120)
    return p.stderr, probe.exists()


def test_trap_prints_the_released_recovery_and_no_revert(tmp_path):
    err, probed = _trap(tmp_path, "released")
    assert "A released close failed or was refused" in err
    assert "Revert (mark pending)" not in err
    assert not probed, "a released close has nothing to probe or revert"


def test_trap_still_offers_the_retry_for_another_status(tmp_path):
    # The control: with the same harness, a blocked close keeps the generic recovery, so the
    # branch above is not just a trap that prints one fixed text for every status. No branch
    # prints a revert any more (2026-11-24).
    err, probed = _trap(tmp_path, "blocked")
    assert "Retry: bash core/scripts/iteration-close.sh --phase verify" in err
    assert "Revert (mark pending)" not in err


def test_the_publish_runs_before_the_released_branch_so_released_units_are_not_stranded():
    """: the worker carrier publish must run BEFORE the released branch returns,
    so a unit that committed code and then released carries its commit to the carrier ref."""
    body = _do_verify_body()
    publish_at = body.find("--publish-worker")
    assert publish_at != -1, "no --publish-worker call found in do_verify"
    released_at = body.find('[[ "$GOAL_STATUS" == "released" ]]')
    assert released_at != -1, "do_verify no longer branches on --status released"
    assert publish_at < released_at, (
        "the publish must run before the released branch (g-306-726): "
        "a released unit's commits strand on no remote ref if the branch returns first"
    )
