"""The worker close writes its own hand-off row (worker-loop Phase 4b), .

A worker Body's completed unit reaches the reducer only through its
goals_completed_this_session row: body-merge.py's _stamp_merged_goal_ids diffs that slot
across the merge, and worker_retrospective.py runs the reducer-only lanes for exactly those
ids. Phase 4b left the row to the Body. Measured 2026-11-26 on the live worker sessions of
nine Bodies: 2 of the 7 one-off units they had closed had no row in the slot. One Body went
straight from its close to its next cycle; the other spent 75 minutes sending helpers to
decide whether the step was still due. do_verify now writes the row through
_worker_handoff_row and says so in its worker line.

HOW THESE TESTS RUN THE REAL CODE. The function, the call site and the worker-line block are
cut out of iteration-close.sh at test time and run by bash, with the three wrappers the
function calls (aspirations-query.sh, wm-read.sh, wm-append.sh) replaced by stubs in a temp
SCRIPT_DIR. CORE_ROOT is the real core/, so the work-class fallback imports the real resolver.
"""
import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_script import run_bash_text  # noqa: E402
from test_post_status_stamps_are_non_fatal import CLOSE_SH, STATUS_WRITE, _do_verify_body  # noqa: E402
from test_iteration_close_landed_line import COMPLETE_BY, DEEP_NEXT, LANDED, _block  # noqa: E402

CORE = CLOSE_SH.parent.parent
GID = "g-999-01"
OLD_STEP = "Phase 4b (hand-off row) then Phase 5"


def _function() -> str:
    src = CLOSE_SH.read_text(encoding="utf-8")
    start = src.index("_worker_handoff_row() {")
    return src[start:src.index("\n}\n", start) + 3]


def _call_site() -> str:
    src = CLOSE_SH.read_text(encoding="utf-8")
    start = src.index("    # Worker-loop Phase 4b, done here")
    return src[start:src.index("\n    fi\n", start) + 8]


STUBS = {
    "aspirations-query.sh": '[ -n "${STUB_REC_FILE:-}" ] || exit 1\ncat "$STUB_REC_FILE"\n',
    "wm-read.sh": '[ "${STUB_READ_RC:-0}" = 0 ] || exit "$STUB_READ_RC"\ncat "$STUB_SLOT_FILE"\n',
    "wm-append.sh": 'echo "$*" >> "$STUB_LOG.args"\ncat >> "$STUB_LOG"\nexit "${STUB_APPEND_RC:-0}"\n',
}


def _write(tmp_path, name, obj):
    p = tmp_path / name
    p.write_text(obj if isinstance(obj, str) else json.dumps(obj), encoding="utf-8")
    return p


def _handoff(tmp_path, record, slot=(), recurring="false", read_rc="0", append_rc="0"):
    """(HANDOFF_ROW, appended rows, wm-append argv lines) for one run of the real function."""
    stubs = tmp_path / "stubs"
    stubs.mkdir(exist_ok=True)
    for name, body in STUBS.items():
        _write(stubs, name, "#!/usr/bin/env bash\n" + body)
    log = tmp_path / "append.log"
    env = {k: v for k, v in os.environ.items() if not k.startswith("STUB_")}
    env.update(T_GID=GID, T_REC=recurring, T_STUBS=str(stubs), T_CORE=str(CORE), STUB_LOG=str(log),
               STUB_SLOT_FILE=str(_write(tmp_path, "slot.json", list(slot))),
               STUB_READ_RC=read_rc, STUB_APPEND_RC=append_rc)
    if record is not None:
        env["STUB_REC_FILE"] = str(_write(tmp_path, "rec.json", record))
    harness = ('set -euo pipefail\nGOAL_ID="$T_GID"; IS_RECURRING="$T_REC"\n'
               'SCRIPT_DIR="$T_STUBS"; CORE_ROOT="$T_CORE"\n'
               + _function() + '\n_worker_handoff_row\necho "HANDOFF_ROW=$HANDOFF_ROW"\n')
    r = run_bash_text(harness, capture_output=True, text=True, timeout=60, env=env)
    assert r.returncode == 0, (r.returncode, r.stdout, r.stderr)
    state = [ln for ln in r.stdout.splitlines() if ln.startswith("HANDOFF_ROW=")][-1].split("=", 1)[1]
    rows = [json.loads(ln) for ln in log.read_text().splitlines()] if log.exists() else []
    args = Path(str(log) + ".args").read_text().split() if Path(str(log) + ".args").exists() else []
    return state, rows, args


REC = {"id": GID, "asp_id": "asp-999", "work_class": "framework", "category": "environment-mind-bridge"}


@pytest.fixture(autouse=True)
def _dirs(tmp_path):
    """Sub-folders for the tests that run the function twice (case and control)."""
    for sub in ("a", "b"):
        (tmp_path / sub).mkdir()


def test_a_one_off_close_writes_the_row_from_the_record(tmp_path):
    state, rows, args = _handoff(tmp_path, [REC])
    assert state == "written", state
    assert rows == [{"goal_id": GID, "aspiration_id": "asp-999", "recurring": False, "work_class": "framework"}], rows
    assert args == ["goals_completed_this_session"], args


def test_a_one_off_goal_already_in_the_slot_is_not_written_twice(tmp_path):
    state, rows, _ = _handoff(tmp_path / "a", [REC], slot=[{"goal_id": GID, "aspiration_id": "asp-999"}])
    assert (state, rows) == ("present", []), (state, rows)
    # Control: the same slot holding only ANOTHER goal's row writes this one.
    state, rows, _ = _handoff(tmp_path / "b", [REC], slot=[{"goal_id": "g-999-02", "aspiration_id": "asp-999"}])
    assert state == "written" and len(rows) == 1, (state, rows)


def test_a_recurring_occurrence_is_written_even_when_older_rows_exist(tmp_path):
    older = [{"goal_id": GID, "aspiration_id": "asp-999", "recurring": True}]
    state, rows, _ = _handoff(tmp_path / "a", [REC], slot=older, recurring="true")
    assert state == "written" and rows and rows[0]["recurring"] is True, (state, rows)
    # Control: the same slot, read as a one-off goal, is already done.
    state, rows, _ = _handoff(tmp_path / "b", [REC], slot=older, recurring="false")
    assert (state, rows) == ("present", []), (state, rows)


def test_work_class_falls_back_to_the_category_and_is_left_out_when_unmapped(tmp_path):
    mapped = {"id": GID, "asp_id": "asp-999", "category": "framework-maintenance"}
    state, rows, _ = _handoff(tmp_path / "a", [mapped])
    assert state == "written" and rows[0].get("work_class") == "framework", rows
    unmapped = {"id": GID, "asp_id": "asp-999", "category": "zzz-unmapped-xyz"}
    state, rows, _ = _handoff(tmp_path / "b", [unmapped])
    assert state == "written" and "work_class" not in rows[0], rows


@pytest.mark.parametrize("record", [None, "not json", [{"id": GID, "category": "x"}], [{"id": "g-999-77", "asp_id": "asp-9"}]],
                         ids=["query-failed", "unparseable", "no-asp_id", "other-goal-only"])
def test_an_unreadable_record_writes_nothing_and_says_so(tmp_path, record):
    state, rows, _ = _handoff(tmp_path, record)
    assert state.startswith("failed:the goal record could not be read") and rows == [], (state, rows)


def test_a_refused_append_is_named(tmp_path):
    state, _, _ = _handoff(tmp_path, [REC], append_rc="1")
    assert state == "failed:wm-append refused the row", state


def test_an_unreadable_slot_still_writes_the_row(tmp_path):
    """The fail direction: a duplicate row is deduped downstream, a missing one is lost."""
    state, rows, _ = _handoff(tmp_path, [REC], read_rc="1")
    assert state == "written" and len(rows) == 1, (state, rows)


def test_a_record_larger_than_one_environment_string_is_read(tmp_path):
    big = dict(REC, progress_note="x" * 200_000)
    assert len(json.dumps([big])) > 131072
    state, rows, _ = _handoff(tmp_path, [big])
    assert state == "written" and len(rows) == 1, (state, rows)


def _gate(**kw):
    env = {k: v for k, v in os.environ.items() if k not in ("BODY_ROLE", "RECURRING_TALLY_OWNER")}
    env.update(T_STATUS=kw.get("status", "completed"), T_DRAIN=kw.get("drain", ""))
    if kw.get("role", "worker"):
        env["BODY_ROLE"] = kw.get("role", "worker")
    if kw.get("owner"):
        env["RECURRING_TALLY_OWNER"] = kw["owner"]
    harness = ('set -euo pipefail\n_worker_handoff_row() { echo CALLED; }\n'
               'f() {\nGOAL_STATUS="$T_STATUS"; DRAIN="$T_DRAIN"\n' + _call_site() + '\n}\nf\necho GATE-END\n')
    r = run_bash_text(harness, capture_output=True, text=True, timeout=30, env=env)
    assert r.returncode == 0 and r.stdout.rstrip().endswith("GATE-END"), (r.returncode, r.stdout, r.stderr)
    return "CALLED" in r.stdout


def test_the_close_writes_the_row_only_for_a_workers_own_completed_close():
    assert _gate()
    assert not _gate(role="")
    assert not _gate(drain="true")
    assert not _gate(owner="recurring-close")
    assert not _gate(status="blocked")
    assert not _gate(status="skipped")


def test_the_row_is_written_after_the_close_and_before_the_worker_lines():
    lines = _do_verify_body().splitlines()
    code = [i for i, ln in enumerate(lines) if not ln.strip().startswith("#")]
    call = [i for i in code if lines[i].strip() == "_worker_handoff_row"]
    landed = [i for i in code if "CLOSE LANDED (worker Body)" in lines[i] or DEEP_NEXT in lines[i]]
    status = [i for i in code if STATUS_WRITE in lines[i]]
    complete_by = [i for i in code if COMPLETE_BY in lines[i]]
    assert len(call) == 1 and landed and len(status) == 1 and len(complete_by) == 1, (call, landed, status, complete_by)
    assert max(status[0], complete_by[0]) < call[0] < min(landed)


def _lines(handoff, status="completed", outcome="routine", recurring="false"):
    env = {k: v for k, v in os.environ.items() if k not in ("RECURRING_TALLY_OWNER", "HANDOFF_ROW")}
    env.update(BODY_ROLE="worker", T_STATUS=status, T_OUTCOME=outcome, T_REC=recurring)
    if handoff is not None:
        env["HANDOFF_ROW"] = handoff
    harness = ('set -euo pipefail\nGOAL_ID="g-999-01"; GOAL_STATUS="$T_STATUS"; OUTCOME="$T_OUTCOME"\n'
               'IS_RECURRING="$T_REC"; DRAIN=""\n' + _block() + '\necho "BLOCK-END"\n')
    r = run_bash_text(harness, capture_output=True, text=True, timeout=30, env=env)
    assert r.returncode == 0 and r.stdout.rstrip().endswith("BLOCK-END"), (r.returncode, r.stdout, r.stderr)
    return [ln for ln in r.stdout.splitlines() if ln.startswith("[iteration-close]")]


KINDS = [dict(outcome="routine"), dict(outcome="deep"), dict(outcome="routine", recurring="true")]


@pytest.mark.parametrize("kind", KINDS, ids=["routine-one-off", "deep-one-off", "recurring"])
@pytest.mark.parametrize("handoff,promised", [
    ("written", "Hand-off row written, so worker-loop Phase 4b is done: do not run it. Continue to worker-loop Phase 5"),
    ("present", "Hand-off row already present, so worker-loop Phase 4b is done: do not run it. Continue to worker-loop Phase 5"),
    ("failed:wm-append refused the row", "Hand-off row NOT written (wm-append refused the row): run worker-loop Phase 4b by hand, then Phase 5"),
])
def test_the_worker_line_names_what_the_close_did_with_the_row(kind, handoff, promised):
    (line,) = _lines(handoff, **kind)
    assert line.startswith((LANDED, DEEP_NEXT)) and promised in line and OLD_STEP not in line, line
    # Control: with no HANDOFF_ROW the same close keeps the old by-hand step.
    (old,) = _lines(None, **kind)
    assert OLD_STEP in old and "Hand-off row" not in old, old


def test_a_blocked_close_writes_no_row_and_says_no_hand_off_row():
    (line,) = _lines("written", status="blocked", outcome="deep")
    assert "No hand-off row" in line and "Hand-off row written" not in line, line
