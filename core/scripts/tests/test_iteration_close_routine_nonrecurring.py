""": iteration-close --phase verify refuses a COMPLETED close labelled routine on a one-off goal.

routine is the label of a recurring goal's occurrence that succeeded and found nothing to act on; every
other close is deep (core/config/execute-protocol-digest.md, Outcome Classification). --outcome was
checked only as an enum, so a one-off close could carry routine: 109 of 625 non-recurring closes in
2026-11 did, and on the worker Bodies the label split by harness rather than by work (rb-102559).

`_refuse_routine_nonrecurring` asks `goal-store-resolve.py --routine-label` before any gate or write. Only
a clean positive refuses (rc 0 and the one-off verdict); an unread record warns and passes, a helper that
predates the mode passes, and --override-routine-nonrecurring passes with one override-bypass-ledger row.
The refusal sets OUTCOME to deep so the EXIT trap's retry line is the corrected call: a recovery hint that
printed the refused flag back is how a small-model Body looped four times on one close (rb-9753).

HOW THESE TESTS RUN THE REAL CODE. As in test_cross_lane_close_audit.py, SCRIPT_DIR holds a COPY of the
real goal-store-resolve.py (it resolves its own dir, so the stand-in aspirations-query.sh beside it is the
one it calls) and a symlink to every other core/scripts entry, so the real ledger writer imports and
writes into a temp world. The real shell functions are extracted from iteration-close.sh and sourced.
Only the store read is faked. The last tests pin the wiring the extraction cannot see.
"""
import importlib.util
import json
import os
import shlex
import shutil
import sys
from pathlib import Path

import pytest

CORE_SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CORE_SCRIPTS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
# Harnesses here run over the 8,186 characters a Windows `bash -c` argument can carry, so they run
# from a file ().
from _bash_script import run_bash_text  # noqa: E402
from test_iteration_close_forward_precondition import _extract  # noqa: E402
from test_post_status_stamps_are_non_fatal import STATUS_WRITE, _do_verify_body  # noqa: E402

_spec = importlib.util.spec_from_file_location("goal_store_resolve", CORE_SCRIPTS / "goal-store-resolve.py")
_gsr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_gsr)

CHECK = "_refuse_routine_nonrecurring"
RECOVERY = "_print_recovery_instructions"
G = "g-999-1"
QUERY_ARGV = f"--goal-field id {G} --full"
WHY = "the record lost its recurring flag in a rehome"


def _rec(**over):
    """The record as `aspirations-query.sh --goal-field id  --full` returns it. A one-off goal's
    record carries no `recurring` key at all (measured 2026-12-17 on a clean row), so the default has none."""
    row = {"id": G, "goal_id": G, "asp_id": "asp-999", "source": "world", "title": "t",
           "status": "in-progress", "category": "framework"}
    row.update(over)
    return row


def _tree(tmp_path: Path, reply, rc: int = 0, helper: "str | None" = "real") -> Path:
    """SCRIPT_DIR: the helper as a COPY, a stand-in aspirations-query.sh that records its argv and serves
    `reply`, and a symlink to every other core/scripts entry. helper: "real" | "old" (predates the mode: it
    ignores the flag, prints a store name, exits 0) | None (no helper at all)."""
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    text = reply if isinstance(reply, str) else json.dumps(reply)
    (tmp_path / "reply.json").write_text(text, encoding="utf-8")
    for entry in CORE_SCRIPTS.iterdir():
        if entry.name in {"goal-store-resolve.py", "aspirations-query.sh", "tests", "__pycache__"}:
            continue
        try:
            os.symlink(entry, scripts / entry.name)
        except OSError as exc:
            # A copied _paths.py would take the temp dir for the project root and the ledger write would
            # fail open, so the override cases would pass for the wrong reason (test_cross_lane_close_audit.py).
            if getattr(exc, "winerror", None) != 1314:  # ERROR_PRIVILEGE_NOT_HELD
                raise
            pytest.skip(f"no symlink privilege on this box (no Developer Mode): {exc}")
    (scripts / "aspirations-query.sh").write_text(
        "#!/usr/bin/env bash\n"
        f'printf "%s\\n" "$*" >> "{(tmp_path / "argv").as_posix()}"\n'
        f'cat "{(tmp_path / "reply.json").as_posix()}"\n'
        f"exit {rc}\n", encoding="utf-8")
    if helper == "real":
        shutil.copy(CORE_SCRIPTS / "goal-store-resolve.py", scripts / "goal-store-resolve.py")
    elif helper == "old":
        (scripts / "goal-store-resolve.py").write_text("print('world')\n", encoding="utf-8")
    return scripts


def _run(tmp_path: Path, reply, *, status: str = "completed", outcome: str = "routine", override: str = "",
         drain: str = "", rc: int = 0, helper: "str | None" = "real"):
    """Source the real check and the real recovery printer. Prints REFUSE_RC=<rc> and OUTCOME_NOW=<value>
    on stdout; on a refusal, prints what the EXIT trap prints for it (rc 2, verify phase) on stderr."""
    scripts = _tree(tmp_path, reply, rc, helper)
    world = tmp_path / "world"
    world.mkdir()
    harness = f"""
set -uo pipefail
SCRIPT_DIR="{scripts.as_posix()}"
GOAL_ID="{G}"; GOAL_STATUS="{status}"; SOURCE="world"; OUTCOME="{outcome}"
DRAIN="{drain}"; KEY_FINDING=""; OVERRIDE_ROUTINE_NONRECURRING={shlex.quote(override)}
SUMMARY="closed the unit"; OVERRIDE_UNCOMMITTED=""; OVERRIDE_MISSING_ARTIFACT=""; OVERRIDE_DOMAIN_SUITE=""
OVERRIDE_CLOSURE_EVIDENCE=""; OUTCOME_NOTE_FILE=""; _CURRENT_PHASE="verify"
export MIND_AGENT="alpha" MIND_WORLD="{world.as_posix()}" STORAGE_BACKEND=local
export MIND_SID="11111111-2222-3333-4444-555555555555"
_probe_goal_status() {{ printf '%s' "in-progress"; }}
{_extract("_winpath")}
{_extract(CHECK)}
{_extract(RECOVERY)}
rc=0; {CHECK} || rc=$?
echo "REFUSE_RC=$rc"
echo "OUTCOME_NOW=$OUTCOME"
[[ $rc -ne 0 ]] && {RECOVERY} 2
exit 0
"""
    return run_bash_text(harness, capture_output=True, text=True, timeout=120)


def _argv(tmp_path: Path):
    """Every call the stand-in query received, or None when it was never called."""
    f = tmp_path / "argv"
    return f.read_text(encoding="utf-8").strip().splitlines() if f.exists() else None


def _rows(tmp_path: Path):
    ledger = tmp_path / "world" / "override-bypass-ledger.jsonl"
    if not ledger.is_file():
        return []
    return [json.loads(ln) for ln in ledger.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _line(stderr: str, label: str) -> str:
    return next((ln.strip() for ln in stderr.splitlines() if ln.strip().startswith(label)), "")


def test_a_one_off_routine_close_is_refused_and_the_retry_is_the_corrected_call(tmp_path):
    p = _run(tmp_path, [_rec()])
    assert "REFUSE_RC=1" in p.stdout, p.stdout + p.stderr
    assert f"REFUSED — {G} is a one-off goal" in p.stderr, p.stderr
    assert "Nothing was written and no gate ran" in p.stderr, p.stderr
    assert "OUTCOME_NOW=deep" in p.stdout, p.stdout
    retry = _line(p.stderr, "Retry:")
    assert (f"--phase verify --goal {G} --status completed --source world --outcome deep "
            '--summary "closed the unit"') in retry, retry
    # The refused flag is never printed back as a command (rb-9753).
    assert "--outcome routine" not in p.stderr, p.stderr
    # One read, through the single-goal query with the whole record.
    assert _argv(tmp_path) == [QUERY_ARGV], _argv(tmp_path)


def test_a_recurring_goals_routine_close_passes_silently(tmp_path):
    """POSITIVE CONTROL for the refusal: the same read of a recurring record passes, and the pass comes
    from a real read."""
    p = _run(tmp_path, [_rec(recurring=True)])
    assert "REFUSE_RC=0" in p.stdout and p.stderr == "", p.stdout + p.stderr
    assert "OUTCOME_NOW=routine" in p.stdout, p.stdout
    assert _argv(tmp_path) == [QUERY_ARGV], _argv(tmp_path)


@pytest.mark.parametrize("status,outcome", [
    ("completed", "deep"), ("skipped", "routine"), ("blocked", "routine"), ("released", "routine"),
])
def test_only_a_completed_routine_close_reads_the_record(tmp_path, status, outcome):
    p = _run(tmp_path, [_rec()], status=status, outcome=outcome)
    assert "REFUSE_RC=0" in p.stdout and p.stderr == "", p.stdout + p.stderr
    assert _argv(tmp_path) is None, "a close this check cannot refuse must not read"


@pytest.mark.parametrize("reply,rc", [
    ("", 1),            # the query failed, e.g. the daemon is down
    ("", 0),            # a goal the live store no longer holds
    ("not json", 0),
    ("[]", 0),
    (json.dumps([_rec(source="agent")]), 0),                      # the other store's row
    (json.dumps([_rec(read_from="peer-mirror-unverified")]), 0),  # a peer-mirror row
    (json.dumps([_rec(id="g-999-10", goal_id="g-999-10")]), 0),   # another goal's row
])
def test_an_unread_record_warns_and_passes(tmp_path, reply, rc):
    p = _run(tmp_path, reply, rc=rc)
    assert "REFUSE_RC=0" in p.stdout and "OUTCOME_NOW=routine" in p.stdout, p.stdout + p.stderr
    assert f"WARN: {G}'s record could not be read, so its routine label was not checked" in p.stderr, p.stderr
    assert "REFUSED" not in p.stderr, p.stderr


def test_the_callers_row_is_found_among_others(tmp_path):
    """POSITIVE CONTROL for the filters above: they still find a clean row from the caller's store."""
    p = _run(tmp_path, [_rec(source="agent", recurring=True), _rec()])
    assert "REFUSE_RC=1" in p.stdout, p.stdout + p.stderr


@pytest.mark.parametrize("helper", ["old", None])
def test_a_helper_that_predates_the_mode_or_none_passes_silently(tmp_path, helper):
    """An old helper answers rc 0 with a store name, so rc 0 alone would refuse every routine close."""
    p = _run(tmp_path, [_rec()], helper=helper)
    assert "REFUSE_RC=0" in p.stdout and p.stderr == "", p.stdout + p.stderr


def test_the_override_passes_a_one_off_and_leaves_exactly_one_ledger_row(tmp_path):
    p = _run(tmp_path, [_rec()], override=WHY)
    assert "REFUSE_RC=0" in p.stdout and "OUTCOME_NOW=routine" in p.stdout, p.stdout + p.stderr
    assert "logged to override-bypass-ledger.jsonl (routine-nonrecurring-close)" in p.stderr, p.stderr
    rows = _rows(tmp_path)
    assert len(rows) == 1, rows
    assert rows[0]["gate"] == "routine-nonrecurring-close" and rows[0]["justification"] == WHY, rows[0]
    assert rows[0]["context"] == {"goal_id": G, "source": "world", "via": "iteration-close verify"}, rows[0]
    assert "slots_filled" not in rows[0], "a single-gate row carries `gate`, not slots (gate-overrides.md)"


def test_an_override_on_a_recurring_goal_writes_no_row(tmp_path):
    """POSITIVE CONTROL pair for the row above: an override that is not needed is not spent."""
    p = _run(tmp_path, [_rec(recurring=True)], override=WHY)
    assert "REFUSE_RC=0" in p.stdout and p.stderr == "", p.stdout + p.stderr
    assert _rows(tmp_path) == []


def test_a_blank_override_does_not_pass_a_one_off(tmp_path):
    p = _run(tmp_path, [_rec()], override="   ")
    assert "REFUSE_RC=1" in p.stdout, p.stdout + p.stderr
    assert _rows(tmp_path) == []


def test_a_drained_close_is_refused_too_and_its_retry_carries_deep(tmp_path):
    """The completed-not-closed drain offers --outcome <deep|routine>; a drained one-off close meets the
    same refusal. rc 2 skips the trap's drain-hold branch, so its retry is printed, carrying deep."""
    p = _run(tmp_path, [_rec()], drain="1")
    assert "REFUSE_RC=1" in p.stdout, p.stdout + p.stderr
    retry = _line(p.stderr, "Retry:")
    assert "--outcome deep" in retry and "--drain --key-finding" in retry, retry


def _recovery_only(override: str) -> str:
    """What the trap prints for a refusal from some LATER step of a close that passed this check."""
    harness = f"""
set -uo pipefail
GOAL_ID="{G}"; GOAL_STATUS="completed"; SOURCE="world"; OUTCOME="routine"
SUMMARY=""; OVERRIDE_UNCOMMITTED=""; OVERRIDE_MISSING_ARTIFACT=""; OVERRIDE_DOMAIN_SUITE=""
OVERRIDE_CLOSURE_EVIDENCE=""; OUTCOME_NOTE_FILE=""; _CURRENT_PHASE="verify"
OVERRIDE_ROUTINE_NONRECURRING={shlex.quote(override)}
_probe_goal_status() {{ printf '%s' "in-progress"; }}
{_extract(RECOVERY)}
{RECOVERY} 1
"""
    return run_bash_text(harness, capture_output=True, text=True, timeout=60).stderr


def test_a_later_refusals_retry_keeps_the_override():
    """Without it, the retry of a one-off close kept routine by the override would be refused here."""
    retry = _line(_recovery_only(WHY), "Retry:")
    assert f'--override-routine-nonrecurring "{WHY}"' in retry, retry


def test_a_later_refusals_retry_without_an_override_names_none():
    """POSITIVE CONTROL for the test above."""
    retry = _line(_recovery_only(""), "Retry:")
    assert retry and "--override-routine-nonrecurring" not in retry, retry


def test_do_verify_calls_the_check_before_its_first_gate_and_the_status_write():
    body = _do_verify_body()
    call = body.find(f"{CHECK} || exit 2")
    assert call != -1, f"do_verify no longer calls {CHECK}"
    before = body.find("_refuse_own_landed_close || exit 3")
    assert before != -1 and before < call, "the check runs after the sibling refusals, which read cheaper"
    for later in ("--publish-worker", "pending-deploys-gate.sh", "domain-suite-gate.py", STATUS_WRITE):
        at = body.find(later)
        assert at != -1, f"do_verify no longer contains {later!r}; re-pin this test"
        assert call < at, f"{CHECK} must run before {later!r}, or a refused close has already moved state"


def test_the_wrapper_parses_the_override_flag():
    """The flag is parsed at the wrapper every close goes through (guard-1532: a refusal that names a flag
    the parser rejects as an unknown arg leaves the escape hatch unreachable)."""
    text = (CORE_SCRIPTS / "iteration-close.sh").read_text(encoding="utf-8")
    assert '\nOVERRIDE_ROUTINE_NONRECURRING=""\n' in text
    assert '--override-routine-nonrecurring) OVERRIDE_ROUTINE_NONRECURRING="$2"' in text


@pytest.mark.parametrize("record,verdict", [
    ({"recurring": True}, "recurring"),
    ({}, "one-off"),
    ({"recurring": False}, "one-off"),
    ({"recurring": None}, "one-off"),
    (None, "unknown"),
    ("not a record", "unknown"),
])
def test_routine_label_is_pure(record, verdict):
    assert _gsr.routine_label(record) == verdict


@pytest.mark.parametrize("record,rc,verdict", [
    (_rec(), 0, "one-off"), (_rec(recurring=True), 1, "recurring"), (None, 2, "unknown"),
])
def test_main_answers_with_one_json_line_and_the_rc(monkeypatch, capsys, record, rc, verdict):
    monkeypatch.setattr(_gsr, "_clean_record", lambda goal_id, given: record)
    monkeypatch.setattr(_gsr, "_audit_routine_override", lambda *a: pytest.fail("no override was given"))
    assert _gsr.main(["goal-store-resolve.py", "--goal", G, "--source", "world", "--routine-label"]) == rc
    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 1 and json.loads(out[0]) == {"goal": G, "verdict": verdict}, out


@pytest.mark.parametrize("audited,said", [
    (True, "logged to override-bypass-ledger.jsonl"), (False, "row was NOT written"),
])
def test_main_an_overridden_one_off_passes_and_says_whether_the_row_landed(monkeypatch, capsys, audited, said):
    calls = []
    monkeypatch.setattr(_gsr, "_clean_record", lambda goal_id, given: _rec())
    monkeypatch.setattr(_gsr, "_audit_routine_override", lambda *a: calls.append(a) or audited)
    rc = _gsr.main(["goal-store-resolve.py", "--goal", G, "--source", "world", "--routine-label",
                    "--override", WHY])
    cap = capsys.readouterr()
    assert rc == 1 and calls == [(G, "world", WHY)], (rc, calls)
    assert json.loads(cap.out.strip()) == {"goal": G, "verdict": "one-off", "override": True, "audited": audited}
    assert said in cap.err, cap.err
