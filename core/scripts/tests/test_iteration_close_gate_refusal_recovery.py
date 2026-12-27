"""A close refused by one of do_verify's gates ends on that gate's name and the re-run, never on a revert.

THE DEFECT (measured 2026-11-24 over 7 days on the worker Bodies: 102 refused verify closes).
After a refusal the EXIT trap's verify branch probes the live status and prints "the status write
did NOT land" and "(No revert needed — the goal is not closed.)", and it then printed
"Revert (mark pending): <a status-pending write>" whenever the live status differed from the
target, which after a refusal is every time. 84 of the 102 carried both lines, the revert was the
last line the trap printed, and two Bodies ran it. A pending write reverts nothing this call did
(it wrote no status) and re-arms a held goal without releasing it (guard-3826, guard-2760). The
retry line above it repeated the refused call without saying the gate's fix comes first.

THE FIX. do_verify records which gate refused (_GATE_REFUSED) at each refusal site before the
status write, and the trap ends on "<gate> refused this close before its status write. Fix what
the refusal text above names, then re-run the same close: <the call>". No branch prints a revert.

HOW THESE RUN. The trap tests extract the real _print_recovery_instructions and run it with the
live status stubbed, as test_iteration_close_drain.py does. The wiring tests run the real
_prepass_cheap_gates, do_verify's real domain-suite block and its real closure-evidence and
close-review blocks against stand-in gates (test_iteration_close_prepass.py's stub) and read the
flag they leave. No store is read and nothing is written.
"""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_script import run_bash_text  # noqa: E402
from test_iteration_close_forward_precondition import _extract  # noqa: E402
from test_iteration_close_prepass import GATES, STUB, _dsg_block  # noqa: E402
from test_post_status_stamps_are_non_fatal import _do_verify_body  # noqa: E402

RECOVERY = "_print_recovery_instructions"
GATE_LINE = "refused this close before its status write. Fix what the refusal text above names, then re-run the same close: "
RERUN = "bash core/scripts/iteration-close.sh --phase verify --goal g-999-1 --status completed --source world --outcome deep"
CEG_IF = ('if [[ ( "$GOAL_STATUS" == "completed" || "$GOAL_STATUS" == "skipped" ) '
          '&& -f "$SCRIPT_DIR/closure-evidence-gate.py" ]]; then')
CRG_IF = 'if [[ "$GOAL_STATUS" == "completed" && -f "$SCRIPT_DIR/close-review-gate.py" ]]; then'


def _bash(harness: str, **env):
    """From a file, inputs through the environment (: the harness exceeds what a
    Windows `bash -c` argument carries)."""
    return run_bash_text(harness, capture_output=True, text=True, timeout=120, env={**os.environ, **env})


def _last(stderr: str) -> str:
    lines = [ln.strip() for ln in stderr.splitlines() if ln.strip()]
    return lines[-1] if lines else ""


def _line(stderr: str, label: str) -> str:
    return next((ln.strip() for ln in stderr.splitlines() if ln.strip().startswith(label)), "")


# ─── 1. what the trap prints ──────────────────────────────────────────────

def _recovery(live: str, gate: str, drain: str = "", key_finding: str = "") -> str:
    """What the EXIT trap prints after a verify call exits 1 with the live status reading `live`
    and `gate` recorded as the refusing gate ("" = none)."""
    harness = f"""
set -uo pipefail
GOAL_ID="g-999-1"; GOAL_STATUS="completed"; SOURCE="world"; OUTCOME="deep"
SUMMARY=""; OVERRIDE_UNCOMMITTED=""; OVERRIDE_MISSING_ARTIFACT=""; OVERRIDE_DOMAIN_SUITE=""
OVERRIDE_CLOSURE_EVIDENCE=""; OUTCOME_NOTE_FILE=""; _CURRENT_PHASE="verify"
DRAIN="$T_DRAIN"; KEY_FINDING="$T_KF"
if [[ -n "$T_GATE" ]]; then _GATE_REFUSED="$T_GATE"; fi
_probe_goal_status() {{ printf '%s' "$T_LIVE"; }}
{_extract(RECOVERY)}
{RECOVERY} 1
"""
    return _bash(harness, T_DRAIN=drain, T_KF=key_finding, T_LIVE=live, T_GATE=gate).stderr


def test_a_gate_refusal_ends_on_the_gate_and_the_re_run():
    err = _recovery("in-progress", "closure-evidence-gate")
    last = _last(err)
    assert last.startswith("closure-evidence-gate " + GATE_LINE + RERUN), err
    assert "the status write did NOT land" in err, err  # the probe still reports the record
    assert not _line(err, "Retry:") and "Revert (mark pending)" not in err, err


def test_control_without_a_gate_the_plain_retry_stays_and_no_revert_is_offered():
    err = _recovery("in-progress", "")
    assert _last(err).startswith("Retry: " + RERUN), err
    assert GATE_LINE not in err and "Revert (mark pending)" not in err, err


def test_an_unreadable_status_keeps_its_hedge_and_still_ends_on_the_gate():
    err = _recovery("", "domain-suite-gate")
    assert "may be in indeterminate state" in err, err
    assert _last(err).startswith("domain-suite-gate " + GATE_LINE), err


def test_a_drained_close_keeps_the_drain_remedy():
    err = _recovery("in-progress", "closure-evidence-gate", drain="true", key_finding="the drain's finding")
    assert "Drained close: do not retry it and do not revert it." in err, err
    assert GATE_LINE not in err, err


# The printed call is typed again as it stands ("the Retry line below is the whole call"). Between double quotes the
# shell runs what the note has in backticks, drops its $5 and ends at its first quote.
WORDS = """OUTCOME 1: MET \u2014 read with `echo ran`, $(echo ran) and "body.sh log"; it's $5 a draw at the Mind's own C:\\temp\\x.
OUTCOME 2: MET \u2014 ${HOME} & more"""
TEXTS = {"SUMMARY": "--summary", "OVERRIDE_UNCOMMITTED": "--override-uncommitted",
         "OVERRIDE_MISSING_ARTIFACT": "--override-missing-artifact", "OVERRIDE_DOMAIN_SUITE": "--override-domain-suite",
         "OVERRIDE_CLOSURE_EVIDENCE": "--override-closure-evidence",
         "OVERRIDE_ROUTINE_NONRECURRING": "--override-routine-nonrecurring",
         "OVERRIDE_RESIDUAL": "--override-residual", "OVERRIDE_STALE_SOURCE": "--override-stale-source",
         "OVERRIDE_CLOSE_REVIEW": "--override-close-review", "OVERRIDE_NOTE_MARKER": "--override-note-marker",
         "OUTCOME_NOTE_FILE": "--outcome-note-file", "NARRATIVE_FILE": "--narrative-file",
         "KEY_FINDING": "--key-finding"}


def _retyped(**given) -> list:
    """The words the printed retry hands over when a shell runs it as it stands."""
    names = [*TEXTS, "SUMMARY_FILE", "DRAIN"]
    harness = f"""
set -uo pipefail
GOAL_ID="g-999-1"; GOAL_STATUS="completed"; SOURCE="world"; OUTCOME="deep"; _CURRENT_PHASE="verify"
{"; ".join(f'{n}="$T_{n}"' for n in names)}
_probe_goal_status() {{ printf '%s' "in-progress"; }}
{_extract(RECOVERY)}
{RECOVERY} 2
"""
    err = _bash(harness, **{f"T_{n}": given.get(n, "") for n in names}).stderr
    call = err.split("Retry: bash core/scripts/iteration-close.sh ", 1)[1]
    words = run_bash_text("printf '%s\\0' " + call, capture_output=True, text=True, timeout=120).stdout
    return words.rstrip("\n").split("\0")[:-1]


@pytest.mark.parametrize("name,flag", TEXTS.items())
def test_the_retry_gives_back_each_text_word_for_word(name, flag):
    words = _retyped(**{name: WORDS})
    assert words[words.index(flag) + 1] == WORDS, words


def test_the_retry_of_a_summary_file_names_the_file():
    words = _retyped(SUMMARY=WORDS, SUMMARY_FILE="agents/rowan/temp/my note.md")
    assert words[words.index("--summary-file") + 1] == "agents/rowan/temp/my note.md", words
    assert "--summary" not in words, words


# ─── 2. which gate do_verify records ──────────────────────────────────────

def _block(if_line: str, marker: str) -> str:
    """The real do_verify block opened by `if_line`, up to its own closing fi."""
    lines = _do_verify_body().splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.strip() == if_line)
    indent = lines[start][: len(lines[start]) - len(lines[start].lstrip())]
    end = next(i for i in range(start + 1, len(lines)) if lines[i] == f"{indent}fi")
    block = "\n".join(lines[start:end + 1])
    assert marker in block, block
    return block


def _flag(tmp_path: Path, body: str, *, pre=4, full=0, ceg=0, crg=0, uwg=0):
    """Run `body` inside a function against the stand-in gates; returns (rc, flag)."""
    scripts, core = tmp_path / "scripts", tmp_path / "core"
    scripts.mkdir(exist_ok=True)
    (core / "logs").mkdir(parents=True, exist_ok=True)
    for g in GATES:
        (scripts / g).write_text(STUB, encoding="utf-8")
    harness = f"""
set -uo pipefail
SCRIPT_DIR="$T_SCRIPTS"; CORE_ROOT="$T_CORE"
GOAL_ID="g-999-01"; SOURCE="world"; GOAL_STATUS="completed"; DRAIN=""
SUMMARY="the close's summary"; NARRATIVE_FILE=""; OUTCOME_NOTE_FILE=""; NOTE_STAGED=0
OVERRIDE_CLOSURE_EVIDENCE=""; OVERRIDE_NOTE_MARKER=""; OVERRIDE_CLOSE_REVIEW=""
OVERRIDE_UNCOMMITTED=""; OVERRIDE_DOMAIN_SUITE=""
python3() {{ "$T_PY" "$@"; }}
_probe_is_recurring() {{ printf '%s' "false"; }}
{_extract("_winpath")}
{_extract("_prepass_cheap_gates")}
_verify_slice() {{
    local AUTO_OVERRIDE_UNCOMMITTED=""
{body}
    return 0
}}
rc=0; _verify_slice || rc=$?
echo "VERIFY_RC=$rc"
echo "GATE_REFUSED=[${{_GATE_REFUSED:-}}]"
"""
    p = _bash(harness, T_SCRIPTS=scripts.as_posix(), T_CORE=core.as_posix(),
              T_CALLS=str(tmp_path / "calls.jsonl"), T_PY=Path(sys.executable).as_posix(),
              T_RC_DSG_PRE=str(pre), T_RC_DSG_FULL=str(full), T_RC_CEG=str(ceg),
              T_RC_CRG=str(crg), T_RC_UWG=str(uwg), MIND_AGENT="nobody-test-agent",
              STORAGE_BACKEND="local")
    assert "VERIFY_RC=" in p.stdout, p.stdout + p.stderr
    rc = int(p.stdout.rsplit("VERIFY_RC=", 1)[1].split()[0])
    return rc, p.stdout.rsplit("GATE_REFUSED=[", 1)[1].split("]", 1)[0]


@pytest.mark.parametrize("rcs,expected", [
    ({"ceg": 3}, "closure-evidence-gate"),
    ({"crg": 1}, "close-review-gate"),
    ({"uwg": 3}, "uncommitted-work-gate"),
    ({"ceg": 3, "uwg": 3}, "closure-evidence-gate and uncommitted-work-gate"),
    ({"full": 1}, "domain-suite-gate"),
], ids=["closure-evidence", "close-review", "uncommitted-work", "two-cheap-gates", "domain-suite"])
def test_the_domain_suite_block_records_the_refusing_gate(tmp_path, rcs, expected):
    rc, flag = _flag(tmp_path, _dsg_block(), **rcs)
    assert rc == 1 and flag == expected, (rc, flag)


def test_control_a_close_no_gate_refuses_records_nothing(tmp_path):
    rc, flag = _flag(tmp_path, _dsg_block())
    assert rc == 0 and flag == "", (rc, flag)


@pytest.mark.parametrize("if_line,marker,rcs,expected", [
    (CEG_IF, "REFUSED — CLOSURE EVIDENCE", {"ceg": 3}, "closure-evidence-gate"),
    (CRG_IF, "REFUSED — CLOSE REVIEW", {"crg": 1}, "close-review-gate"),
], ids=["closure-evidence", "close-review"])
def test_the_gates_after_the_suite_record_themselves(tmp_path, if_line, marker, rcs, expected):
    body = _block(if_line, marker)
    rc, flag = _flag(tmp_path, body, **rcs)
    assert rc == 1 and flag == expected, (rc, flag)
    rc, flag = _flag(tmp_path, body)  # control: the same block, its gate passing
    assert rc == 0 and flag == "", (rc, flag)
