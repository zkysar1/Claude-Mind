""": iteration-close --phase verify refuses to close a goal another session already COMPLETED.

The incident (g-369-369, 2026-10-16): Body 76538359 took the goal over from Body 46cfb366,
which completed it at 10:24:50. The taker had no read of the goal's own status, went on
working the finished goal until its close was refused at 14:32:31, and closed it at 16:28:06,
signing an addendum onto the first closer's outcome_note. The first completion's
completed_at / completed_by_sid survived only because the daemon stamps them first-wins
(test_completed_by_sid_stamp.py); the taker's narrative still landed on the record.

`_refuse_completed_elsewhere` is the close-side half of the fix: do_verify asks
`goal-store-resolve.py --completed-elsewhere` before any gate or write, and a clean positive
refuses the close with nothing written. Only a clean positive refuses: every other answer
(open, completed by this very session, unknown, no session, a drained close, no helper, a
helper that predates the mode) passes, so the guard can remove a double close and can never
block a close it cannot prove is one.

HOW THESE TESTS RUN THE REAL CODE. As in test_iteration_close_candidate_close.py, the
behavioural tests extract the real functions from iteration-close.sh at test time and source
them. Here the helper is the REAL goal-store-resolve.py, copied beside a stand-in
aspirations-query.sh that serves a fixed reply and records how it was called, so the whole
chain shell function -> helper subprocess -> single-goal query runs; only the store read is
faked. The last tests pin the wiring the extraction cannot see: do_verify calls the guard
before its first gate and before the status write.
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE_SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
# Harnesses here run 14-17 KB, over the 8,186 characters a Windows `bash -c` argument
# can carry, so they run from a file ().
from _bash_script import run_bash_text  # noqa: E402
from test_iteration_close_forward_precondition import _extract  # noqa: E402
from test_post_status_stamps_are_non_fatal import STATUS_WRITE, _do_verify_body  # noqa: E402

CHECK = "_refuse_completed_elsewhere"
RECOVERY = "_print_recovery_instructions"
G369 = "g-369-369"
COMPLETER = "46cfb3662583401b9555e323e14ee7ae"          # as the daemon stamps it (bare)
COMPLETER_ENV = "46cfb366-2583-401b-9555-e323e14ee7ae"  # as $MIND_SID spells it (dashed)
TAKER_ENV = "76538359-39d6-401e-8f7d-bf6ad6b333e4"
QUERY_ARGV = f"--goal-field id {G369} --full"


def _g369(**over):
    """The completed record as `aspirations-query.sh --goal-field id  --full` returns it."""
    row = {"id": G369, "goal_id": G369, "source": "world", "asp_id": "asp-369", "status": "completed",
           "completed_at": "2026-10-16T10:24:50", "completed_by": "alpha", "completed_by_sid": COMPLETER,
           "completed_by_role": "worker", "executed_by": "alpha",
           "executed_by_sid": TAKER_ENV.replace("-", ""), "outcome_note": "x" * 19232}
    row.update(over)
    return row


def _scripts(tmp_path: Path, reply, rc: int = 0, helper: "str | None" = "real") -> Path:
    """A SCRIPT_DIR holding the helper and a stand-in aspirations-query.sh.

    helper: "real" copies goal-store-resolve.py (and the modules it imports), "old" installs one
    that predates the mode (it ignores the flag, prints a store name and exits 0), None installs none.
    """
    scripts = tmp_path / "scripts"
    scripts.mkdir(exist_ok=True)
    text = reply if isinstance(reply, str) else json.dumps(reply)
    (tmp_path / "reply.json").write_text(text, encoding="utf-8")
    (scripts / "aspirations-query.sh").write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$*" >> "{(tmp_path / "argv").as_posix()}"\n'
        f'cat "{(tmp_path / "reply.json").as_posix()}"\n'
        f"exit {rc}\n",
        encoding="utf-8",
    )
    if helper == "real":
        shutil.copy(CORE_SCRIPTS / "goal-store-resolve.py", scripts / "goal-store-resolve.py")
        # The helper's local import closure: a module missing here makes the copied helper die on import,
        # the guard fails open, and every refusal test reads REFUSE_RC=0 (goal_id_patterns: ).
        for module in ("_runtime_bash.py", "_dependency_graph.py", "cadence_signals.py", "goal_id_patterns.py"):
            shutil.copy(CORE_SCRIPTS / module, scripts / module)
    elif helper == "old":
        (scripts / "goal-store-resolve.py").write_text("print('world')\n", encoding="utf-8")
    return scripts


def _run(tmp_path: Path, reply, *, sid: str = TAKER_ENV, drain: str = "", rc: int = 0,
         helper: "str | None" = "real", goal_status: str = "completed"):
    """Source the real guard and the real recovery printer; print REFUSE_RC=<rc> on stdout.

    On a refusal the harness then runs what the EXIT trap runs for rc 2 in the verify phase, with
    _probe_goal_status stubbed to leave a marker file when called, so a test can tell whether the
    trap consulted the store (it must not: nothing was written, there is nothing to revert).
    """
    scripts = _scripts(tmp_path, reply, rc, helper)
    harness = f"""
set -uo pipefail
SCRIPT_DIR="{scripts.as_posix()}"
GOAL_ID="{G369}"; GOAL_STATUS="{goal_status}"; SOURCE="world"; OUTCOME="deep"
DRAIN="{drain}"; MIND_SID="{sid}"
SUMMARY=""; OVERRIDE_UNCOMMITTED=""; OVERRIDE_MISSING_ARTIFACT=""; OVERRIDE_DOMAIN_SUITE=""
OVERRIDE_CLOSURE_EVIDENCE=""; OUTCOME_NOTE_FILE=""; _CURRENT_PHASE="verify"
_probe_goal_status() {{ touch "{(tmp_path / "probe-called").as_posix()}"; printf '%s' "completed"; }}
{_extract("_winpath")}
{_extract(CHECK)}
{_extract(RECOVERY)}
rc=0; {CHECK} || rc=$?
echo "REFUSE_RC=$rc"
[[ $rc -ne 0 ]] && {RECOVERY} 2
exit 0
"""
    return run_bash_text(harness, capture_output=True, text=True, timeout=120)


def _argv(tmp_path: Path):
    """Every call the stand-in query received, or None when it was never called."""
    f = tmp_path / "argv"
    return f.read_text(encoding="utf-8").strip().splitlines() if f.exists() else None


def _recovery_only(live: str = "completed", goal_status: str = "completed", flagged: bool = False) -> str:
    """What the trap prints for a verify-phase failure that did NOT come from this guard."""
    harness = f"""
set -uo pipefail
GOAL_ID="{G369}"; GOAL_STATUS="{goal_status}"; SOURCE="world"; OUTCOME="deep"
SUMMARY=""; OVERRIDE_UNCOMMITTED=""; OVERRIDE_MISSING_ARTIFACT=""; OVERRIDE_DOMAIN_SUITE=""
OVERRIDE_CLOSURE_EVIDENCE=""; OUTCOME_NOTE_FILE=""; _CURRENT_PHASE="verify"
{"_COMPLETED_ELSEWHERE=1" if flagged else ""}
_probe_goal_status() {{ printf '%s' "{live}"; }}
{_extract(RECOVERY)}
{RECOVERY} 1
"""
    return run_bash_text(harness, capture_output=True, text=True, timeout=60).stderr


def test_the_takers_close_is_refused_and_names_the_completer(tmp_path):
    """The  shape: a completed record whose stamp is another session's, and a taker
    whose $MIND_SID is dashed against a bare stamp."""
    p = _run(tmp_path, [_g369()])
    assert "REFUSE_RC=1" in p.stdout, p.stdout + p.stderr
    assert f"{G369} was already COMPLETED by another session" in p.stderr, p.stderr
    assert COMPLETER in p.stderr and "2026-10-16T10:24:50" in p.stderr, p.stderr
    assert "Nothing was written and no gate ran" in p.stderr and "Do not retry this close" in p.stderr, p.stderr
    # The refusal prints the helper's one JSON line, never the 19 KB outcome_note behind it.
    assert len(p.stderr) < 4000, len(p.stderr)
    # One read, through the single-goal query.
    assert _argv(tmp_path) == [QUERY_ARGV], _argv(tmp_path)


@pytest.mark.parametrize("target", ["skipped", "blocked"])
def test_a_skip_or_a_block_of_a_goal_someone_else_completed_is_refused_too(tmp_path, target):
    """The guard is about the RECORD, not the target status. A taker that finds the goal moot and
    skips it, or hits a blocker and blocks it, would write over a completed status just as a
    second completion would."""
    p = _run(tmp_path, [_g369()], goal_status=target)
    assert "REFUSE_RC=1" in p.stdout, p.stdout + p.stderr
    assert f"{G369} was already COMPLETED by another session" in p.stderr, p.stderr


def test_the_refusal_leaves_no_retry_and_no_revert_for_the_trap_to_print(tmp_path):
    """The trap's verify branch would otherwise offer 'Revert (mark pending)' for a goal that is
    another session's COMPLETED one: following it would re-open their record. It must also not
    spend a store read on a probe whose answer cannot change what it prints."""
    p = _run(tmp_path, [_g369()])
    assert "REFUSE_RC=1" in p.stdout, p.stdout + p.stderr
    assert "Refused before any write" in p.stderr and "No retry and no revert apply" in p.stderr, p.stderr
    assert "Retry:" not in p.stderr and "Revert (mark pending)" not in p.stderr, p.stderr
    assert not (tmp_path / "probe-called").exists(), "the trap probed the store after a clean refusal"


def test_a_later_refusal_keeps_the_traps_retry():
    """POSITIVE CONTROL for the test above: without the flag the same trap still prints the
    plain retry, so the short-circuit is the guard's alone. No branch prints a revert any
    more (2026-11-24)."""
    stderr = _recovery_only("pending")
    assert "Retry:" in stderr and "Revert (mark pending)" not in stderr, stderr
    assert "Refused before any write" not in stderr, stderr


def test_the_flag_alone_selects_the_short_circuit():
    stderr = _recovery_only("pending", flagged=True)
    assert "Refused before any write" in stderr and "Retry:" not in stderr, stderr


@pytest.mark.parametrize("sid", [COMPLETER_ENV, COMPLETER, COMPLETER_ENV.upper()],
                         ids=["dashed", "bare", "upper"])
def test_the_completers_own_retried_close_passes(tmp_path, sid):
    """POSITIVE CONTROL: a close that half-ran and is retried by the session that completed the
    goal must go on, in whichever spelling the sid arrives."""
    p = _run(tmp_path, [_g369()], sid=sid)
    assert "REFUSE_RC=0" in p.stdout and p.stderr == "", p.stdout + p.stderr
    assert _argv(tmp_path) == [QUERY_ARGV], "a pass here must come from a real read"


@pytest.mark.parametrize("status", ["pending", "in-progress", "blocked"])
def test_a_goal_that_is_not_completed_goes_on_to_its_gates(tmp_path, status):
    p = _run(tmp_path, [_g369(status=status)])
    assert "REFUSE_RC=0" in p.stdout and p.stderr == "", p.stdout + p.stderr
    assert _argv(tmp_path) == [QUERY_ARGV], _argv(tmp_path)


@pytest.mark.parametrize("reply,rc", [
    ("", 1),                                  # the query failed, e.g. the daemon is down
    ("", 0),                                  # a goal the live store no longer holds: 0 bytes
    ("not json", 0),
    ("[]", 0),
    (json.dumps({"error": "unverified"}), 0),
    (json.dumps([_g369(read_from="peer-mirror-unverified")]), 0),   # a mirror row can lag the store
    (json.dumps([_g369(source="agent")]), 0),                       # the other queue's row
    (json.dumps([_g369(id="g-369-37", goal_id="g-369-37")]), 0),    # another goal's row
])
def test_anything_short_of_a_clean_positive_read_fails_open(tmp_path, reply, rc):
    p = _run(tmp_path, reply, rc=rc)
    assert "REFUSE_RC=0" in p.stdout and p.stderr == "", p.stdout + p.stderr


def test_a_completion_with_no_completer_stamp_fails_open(tmp_path):
    """A record older than completed_by_sid: nothing to compare, so the close is not refused."""
    row = _g369()
    del row["completed_by_sid"]
    p = _run(tmp_path, [row])
    assert "REFUSE_RC=0" in p.stdout and p.stderr == "", p.stdout + p.stderr


def test_a_drained_close_is_exempt_and_never_reads(tmp_path):
    """The completed-not-closed drain exists to finish a close whose closer ran none of the unit."""
    p = _run(tmp_path, [_g369()], drain="1")
    assert "REFUSE_RC=0" in p.stdout and p.stderr == "", p.stdout + p.stderr
    assert _argv(tmp_path) is None, "an exempt close must not pay for the read"


def test_no_session_id_means_no_check(tmp_path):
    p = _run(tmp_path, [_g369()], sid="")
    assert "REFUSE_RC=0" in p.stdout and p.stderr == "", p.stdout + p.stderr
    assert _argv(tmp_path) is None


def test_a_missing_helper_means_no_check(tmp_path):
    p = _run(tmp_path, [_g369()], helper=None)
    assert "REFUSE_RC=0" in p.stdout and p.stderr == "", p.stdout + p.stderr
    assert _argv(tmp_path) is None


def test_a_helper_that_predates_the_mode_does_not_refuse_every_close(tmp_path):
    """An older helper ignores --completed-elsewhere, resolves the store and exits 0. rc 0 alone
    would read as 'completed elsewhere' and refuse every completed close on that checkout, which
    is how a half-promoted tree would wedge a fleet. The guard needs the verdict word too."""
    p = _run(tmp_path, [_g369()], helper="old")
    assert "REFUSE_RC=0" in p.stdout and p.stderr == "", p.stdout + p.stderr


def test_the_guard_asks_the_helper_with_the_production_call_shape():
    """The helper is called with this goal, this store and this session, and nothing else: the
    harness above proves the chain end to end, this pins the argv it was given."""
    body = _extract(CHECK)
    assert '--goal "$GOAL_ID"' in body and '--source "$SOURCE"' in body, body
    assert '--sid "$MIND_SID"' in body and "--completed-elsewhere" in body, body


def test_do_verify_calls_the_guard_before_its_first_gate_and_the_status_write():
    body = _do_verify_body()
    call = body.find(f"{CHECK} || exit 2")
    assert call != -1, f"do_verify no longer calls {CHECK}"
    for later in ("pending-deploys-gate.sh", "domain-suite-gate.py", STATUS_WRITE):
        at = body.find(later)
        assert at != -1, f"do_verify no longer contains {later!r}; re-pin this test"
        assert call < at, f"{CHECK} must run before {later!r}, or the gates run for nothing"


def test_do_verify_asks_after_the_source_is_resolved_and_the_flags_are_checked():
    """The guard reads $SOURCE and $GOAL_ID: both must be settled (and a missing flag refused at
    entry) before it runs."""
    body = _do_verify_body()
    call = body.find(f"{CHECK} || exit 2")
    assert call != -1
    for earlier in ("_resolve_source", "missing required flag(s)"):
        at = body.find(earlier)
        assert at != -1 and at < call, f"{earlier!r} must precede {CHECK} in do_verify"
