"""rb-103273: a caller's --outcome-note-file on a RECURRING close.

complete-by carries no note, so do_verify's recurring branch had a slot only for a note
staged from --narrative-file. A caller's own --outcome-note-file was never written, and
the closure-evidence write after the status write landed --summary in its place: the
closure-evidence gate had judged the file as the note that would land, and the note that
landed was the summary. Now that write takes the caller's file on a recurring close, and
a missing or empty file is refused before any status write.

Both blocks run as sliced from do_verify, so the assertions read what the real lines do;
a stub closure-evidence-write.sh records the arguments it was given.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(TESTS.parent))
from _runtime_bash import BASH  # noqa: E402  (guard-580: never a bare "bash" argv)
from test_post_status_stamps_are_non_fatal import _do_verify_body  # noqa: E402

REFUSAL_MARK = "# rb-103273: a caller's --outcome-note-file is written after complete-by"
WRITE_START = "_ce_flags=()"
WRITE_IF = 'if (( ${#_ce_src[@]} )); then'
COMPLETE_BY = 'bash "$SCRIPT_DIR/aspirations-complete-by.sh" --source "$SOURCE" "$GOAL_ID"'
FILE_WRITE = '_ce_src=(--summary-file "$OUTCOME_NOTE_FILE")'
RECURRING_IF = 'if [[ "$IS_RECURRING" == "true" ]]; then'


def _lines() -> list[str]:
    return _do_verify_body().splitlines()


def _refusal_block() -> str:
    lines = _lines()
    start = next(n for n, line in enumerate(lines) if REFUSAL_MARK in line)
    if_at = next(n for n in range(start, len(lines)) if lines[n].lstrip().startswith("if "))
    indent = len(lines[if_at]) - len(lines[if_at].lstrip())
    end = next(n for n in range(if_at + 1, len(lines)) if lines[n] == " " * indent + "fi")
    return "\n".join(lines[start:end + 1])


def _write_block() -> str:
    lines = _lines()
    start = next(n for n, line in enumerate(lines) if line.strip() == WRITE_START)
    if_at = next(n for n in range(start, len(lines)) if WRITE_IF in lines[n])
    indent = len(lines[if_at]) - len(lines[if_at].lstrip())
    end = next(n for n in range(if_at + 1, len(lines)) if lines[n] == " " * indent + "fi")
    return "\n".join(lines[start:end + 1])


def _note(tmp_path: Path, text: str = "OUTCOME 1: MET - a full occurrence note.\n") -> Path:
    p = tmp_path / "g-9903-01-note.txt"
    p.write_text(text, encoding="utf-8")
    return p


def _run_write(tmp_path: Path, *, recurring: str, note: str, staged: str = "0",
               summary: str = "a short verify summary") -> "list[str] | None":
    stub_dir = tmp_path / "stubs"
    stub_dir.mkdir(exist_ok=True)
    log = tmp_path / "ce-args.log"
    (stub_dir / "closure-evidence-write.sh").write_text(
        '#!/usr/bin/env bash\nprintf "%s\\n" "$@" > "$T_LOG"\n', encoding="utf-8")
    script = "set -euo pipefail\n" + _write_block() + "\n"
    env = dict(os.environ, STORAGE_BACKEND="local", T_LOG=str(log), SCRIPT_DIR=str(stub_dir),
               GOAL_ID="g-9903-01", SOURCE="world", BODY_ROLE="", IS_RECURRING=recurring,
               OUTCOME_NOTE_FILE=note, NOTE_STAGED=staged, SUMMARY=summary)
    p = subprocess.run([BASH, "-c", script], env=env, capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else None


def _run_refusal(note: str, staged: str = "0") -> subprocess.CompletedProcess:
    script = "set -euo pipefail\nf() {\n" + _refusal_block() + "\nreturn 0\n}\nf\n"
    env = dict(os.environ, STORAGE_BACKEND="local", OUTCOME_NOTE_FILE=note, NOTE_STAGED=staged)
    return subprocess.run([BASH, "-c", script], env=env, capture_output=True, text=True, timeout=60)


# --- the closure-evidence write after the status write -------------------------------

def test_a_recurring_close_writes_the_callers_file_not_the_summary(tmp_path):
    note = _note(tmp_path)
    args = _run_write(tmp_path, recurring="true", note=str(note))
    assert args is not None, "closure-evidence-write.sh was not called"
    assert args[args.index("--summary-file") + 1] == str(note), args
    assert "--summary" not in args, args


def test_a_one_time_close_still_writes_the_summary_there(tmp_path):
    # On a one-time close the file rides the status write itself (the companion note).
    args = _run_write(tmp_path, recurring="false", note=str(_note(tmp_path)))
    assert args is not None and args[args.index("--summary") + 1] == "a short verify summary", args
    assert "--summary-file" not in args, args


def test_a_recurring_close_with_no_file_writes_the_summary(tmp_path):
    args = _run_write(tmp_path, recurring="true", note="")
    assert args is not None and args[args.index("--summary") + 1] == "a short verify summary", args


def test_a_note_staged_from_a_narrative_file_is_not_written_again(tmp_path):
    args = _run_write(tmp_path, recurring="true", note=str(_note(tmp_path)), staged="1")
    assert args is not None and "--summary-file" not in args, args


def test_nothing_to_write_calls_no_writer(tmp_path):
    assert _run_write(tmp_path, recurring="false", note="", summary="") is None


# --- the refusal before the status write --------------------------------------------

@pytest.mark.parametrize("kind", ["missing", "empty"])
def test_a_missing_or_empty_file_is_refused_with_rc_2(tmp_path, kind):
    path = tmp_path / "g-9903-01-note.txt"
    if kind == "empty":
        path.write_text("", encoding="utf-8")
    p = _run_refusal(str(path))
    assert p.returncode == 2, (p.returncode, p.stderr)
    assert "is missing or empty. No status or note was written." in p.stderr, p.stderr


def test_a_file_with_content_passes(tmp_path):
    p = _run_refusal(str(_note(tmp_path)))
    assert p.returncode == 0 and p.stderr == "", (p.returncode, p.stderr)


def test_no_file_passes(tmp_path):
    assert _run_refusal("").returncode == 0


def test_a_staged_note_is_not_judged_by_the_refusal(tmp_path):
    assert _run_refusal(str(tmp_path / "absent.txt"), staged="1").returncode == 0


# --- wiring: refuse before complete-by, write after it -------------------------------

def test_the_refusal_sits_in_the_recurring_branch_before_complete_by_and_the_write_after():
    lines = _lines()
    refusal = next(n for n, line in enumerate(lines) if REFUSAL_MARK in line)
    branch = max(n for n in range(refusal) if RECURRING_IF in lines[n])
    complete_by = next(n for n in range(refusal, len(lines)) if COMPLETE_BY in lines[n])
    file_write = next(n for n, line in enumerate(lines) if FILE_WRITE in line)
    assert branch < refusal < complete_by < file_write, (branch, refusal, complete_by, file_write)
    between = "\n".join(lines[branch + 1:refusal])
    assert "fi" not in between.split(), "the refusal is no longer the first statement of the branch"
