"""guard-7812 / rb-102155 -- a goal close made OUTSIDE the autonomous loop.

An assistant or reader session closes goals through iteration-close.sh too, and
nothing in that session runs the spark, state-update or learning gate. Before this
change such a close still wrote the loop's two single-goal records: the owed-close
slot (pending_close_owed) and the iteration checkpoint (anchored at claim time).
Neither ever cleared, the session's second close was refused both writes, and a
later loop entry on the box would read them as its own unfinished iteration.

Pinned here, each against the REAL source (extracted, never re-typed):
  1. PROBE       the mode case in iteration-close.sh: only reader and assistant count
                 as outside the loop; autonomous, empty, NO_AGENT and a failed probe
                 keep the loop's behaviour, which loses nothing. A live worker Body
                 (BODY_ROLE=worker) is in the loop whatever its box's mode file reads.
  2. GATES       the slot write and the knowledge_debt record are mutually exclusive
                 and together arm on exactly the closes the slot gate armed on before.
  3. RECORD      _record_outside_loop_owed_learning files one knowledge_debt row of a
                 shape wm.py accepts, and survives a failed append with a WARN.
  4. CHECKPOINT  _checkpoint_refresh and _checkpoint_update write nothing outside the
                 loop and still write inside it.
  5. NEXT        the outside-loop NEXT line names no loop phase to run.
  6. CLAIM       aspirations-claim.sh anchors no checkpoint for a reader or assistant
                 session and still anchors one for the loop, a live worker Body included.

NOT COVERED, so a green run is not read as more than it is: no end-to-end
`--phase verify` run (it calls daemon-routed wrappers, the same limit
test_close_owed_sentinel.py states), and whether the model follows the NEXT line.

Rationale: core/config/rationale/owed-close-sentinel.md
"""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = TESTS_DIR.parent
for _p in (CORE_SCRIPTS, TESTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import wm  # noqa: E402
from _bash_helpers import BASH  # noqa: E402  (rb-1472: bin-first absolute bash)

ICS = CORE_SCRIPTS / "iteration-close.sh"
CLAIM = CORE_SCRIPTS / "aspirations-claim.sh"
WRITE = "_write_close_owed_sentinel"
RECORD = "_record_outside_loop_owed_learning"


def _lines(path: Path = ICS) -> list:
    return path.read_text(encoding="utf-8").splitlines()


def _index(lines, pred, start=0, what=""):
    for i in range(start, len(lines)):
        if pred(lines[i]):
            return i
    raise AssertionError(f"{what} not found -- moved or renamed; update this harness")


def _function_source(name: str) -> str:
    lines = _lines()
    start = _index(lines, lambda ln: ln.startswith(f"{name}() {{"), what=f"{name}()")
    end = _index(lines, lambda ln: ln == "}", start + 1, f"the closing brace of {name}()")
    return "\n".join(lines[start:end + 1])


def _exe(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _run(prog: str, env_extra: dict, td: Path) -> subprocess.CompletedProcess:
    _exe(td / "bin" / "python3", f'#!/usr/bin/env bash\nexec {json.dumps(sys.executable)} "$@"\n')
    env = dict(os.environ)
    for k in ("CLOSE_OUTSIDE_LOOP", "BODY_ROLE", "DRAIN"):
        env.pop(k, None)
    env["PATH"] = str(td / "bin") + os.pathsep + env.get("PATH", "")
    env.update(env_extra)
    return subprocess.run([BASH, "-c", prog], env=env, capture_output=True, text=True, timeout=60)


@pytest.fixture
def td():
    d = Path(tempfile.mkdtemp(prefix="close-outside-loop-"))
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ===========================================================================
# 1. PROBE
# ===========================================================================

def _probe_block() -> tuple:
    lines = _lines()
    start = _index(lines, lambda ln: ln.startswith('case "$(bash "$SCRIPT_DIR/session-mode-get.sh"'),
                   what="the session-mode probe")
    esac = _index(lines, lambda ln: ln.strip() == "esac", start + 1, "the probe's esac")
    end = _index(lines, lambda ln: ln.startswith('if [[ "${BODY_ROLE:-}"'), esac + 1, "the live-worker exclusion")
    assert end - esac <= 5, "the live-worker exclusion moved away from the probe; update this harness"
    return start, "\n".join(lines[start:end + 1])


@pytest.mark.parametrize("printed,rc,expected", [
    ("autonomous", 0, "0"),
    ("assistant", 0, "1"),
    ("reader", 0, "1"),
    ("", 0, "0"),            # an empty answer is not evidence the session is outside the loop
    ("NO_AGENT", 0, "0"),
    ("", 1, "0"),            # a failed probe keeps the loop's behaviour
    (None, 0, "0"),          # a missing probe script likewise
])
def test_probe_counts_only_reader_and_assistant_as_outside_the_loop(td, printed, rc, expected):
    _, block = _probe_block()
    if printed is not None:
        _exe(td / "session-mode-get.sh", f"#!/usr/bin/env bash\nprintf '%s\\n' {json.dumps(printed)}\nexit {rc}\n")
    r = _run(f'set -euo pipefail\n{block}\necho "$CLOSE_OUTSIDE_LOOP"\n', {"SCRIPT_DIR": str(td)}, td)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == expected, f"probe printed {printed!r} rc={rc}: got {r.stdout.strip()!r}"


@pytest.mark.parametrize("printed,role,expected", [
    ("assistant", "worker", "0"),   # a live worker reads its box's agent-wide mode, which may say assistant
    ("reader", "worker", "0"),
    ("autonomous", "worker", "0"),
    ("assistant", "", "1"),         # no role: the mode decides
])
def test_probe_keeps_a_live_worker_body_in_the_loop(td, printed, role, expected):
    _, block = _probe_block()
    _exe(td / "session-mode-get.sh", f"#!/usr/bin/env bash\nprintf '%s\\n' {json.dumps(printed)}\n")
    r = _run(f'set -euo pipefail\n{block}\necho "$CLOSE_OUTSIDE_LOOP"\n',
             {"SCRIPT_DIR": str(td), "BODY_ROLE": role}, td)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == expected, f"mode {printed!r} BODY_ROLE={role!r}: got {r.stdout.strip()!r}"


def test_probe_runs_before_any_phase_is_dispatched():
    lines = _lines()
    probe, _ = _probe_block()
    dispatch = _index(lines, lambda ln: ln.strip() == "verify)              do_verify ;;", what="the verify dispatch")
    assert probe < dispatch, "CLOSE_OUTSIDE_LOOP must be set before do_verify runs"


# ===========================================================================
# 2. GATES
# ===========================================================================

def _gate_block(name: str) -> tuple:
    lines = _lines()
    dv = _index(lines, lambda ln: ln.startswith("do_verify() {"), what="do_verify")
    call = _index(lines, lambda ln: ln.strip() == name, dv, f"the call to {name}")
    block = "\n".join(lines[call - 1:call + 2])
    assert block.lstrip().startswith("if [[") and block.rstrip().endswith("fi"), block
    return call, block


COMBOS = [(s, o, d, r, x)
          for s in ("completed", "blocked")
          for o in ("deep", "routine")
          for d in ("", "true")
          for r in ("", "worker")
          for x in ("0", "1")]


@pytest.mark.parametrize("status,outcome,drain,role,outside", COMBOS)
def test_slot_write_and_debt_record_are_exclusive_and_cover_the_old_gate(td, status, outcome, drain, role,
                                                                         outside):
    _, wblock = _gate_block(WRITE)
    _, rblock = _gate_block(RECORD)
    prog = (f"set -euo pipefail\n{WRITE}() {{ echo W; }}\n{RECORD}() {{ echo R; }}\n"
            f"{wblock}\n{rblock}\n")
    env = {"GOAL_STATUS": status, "OUTCOME": outcome, "DRAIN": drain, "CLOSE_OUTSIDE_LOOP": outside}
    if role:
        env["BODY_ROLE"] = role
    r = _run(prog, env, td)
    assert r.returncode == 0, r.stderr
    armed_before = status == "completed" and outcome == "deep" and not drain and role != "worker"
    want = ("R" if outside == "1" else "W") if armed_before else ""
    assert r.stdout.strip() == want, (
        f"status={status} outcome={outcome} drain={drain!r} role={role!r} outside={outside}: "
        f"got {r.stdout.strip()!r}, want {want!r}")


def test_debt_record_is_sited_beside_the_slot_write():
    lines = _lines()
    wcall, _ = _gate_block(WRITE)
    rcall, _ = _gate_block(RECORD)
    stamp = _index(lines, lambda ln: '_queue_close_stamp outcome_class "$OUTCOME"' in ln, wcall,
                   "the outcome_class stamp")
    assert wcall < rcall < stamp, (
        "the record must follow the status write as directly as the slot write does, "
        "ahead of the bookkeeping that can abort the phase (g-115-7663)")


# ===========================================================================
# 3. RECORD
# ===========================================================================

def _run_record(td: Path, append_rc: int) -> tuple:
    argv, stdin = td / "append_argv", td / "append_stdin"
    _exe(td / "wm-append.sh",
         "#!/usr/bin/env bash\n"
         f'printf "%s" "$*" > {json.dumps(str(argv))}\n'
         f"cat > {json.dumps(str(stdin))}\n"
         f"exit {append_rc}\n")
    prog = f"set -euo pipefail\n{_function_source(RECORD)}\n{RECORD}\n"
    r = _run(prog, {"SCRIPT_DIR": str(td), "GOAL_ID": "g-NEW-01", "SOURCE": "world"}, td)
    return r, (argv.read_text(encoding="utf-8") if argv.exists() else None), \
        (stdin.read_text(encoding="utf-8") if stdin.exists() else None)


def test_record_files_one_knowledge_debt_row_that_wm_accepts(td):
    r, argv, stdin = _run_record(td, 0)
    assert r.returncode == 0, r.stderr
    assert argv == "knowledge_debt"
    row = json.loads(stdin)
    assert row["node_key"] is None
    assert row["source_goal"] == "g-NEW-01"
    assert "g-NEW-01" in row["reason"] and "/encode-session" in row["reason"]
    assert row["priority"] == "HIGH"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", row["created"])
    wm._validate_knowledge_debt_entry(row)      # exits nonzero on a shape the store refuses
    assert "OUTSIDE THE LOOP" in r.stderr


def test_record_warns_and_survives_a_failed_append(td):
    r, argv, _ = _run_record(td, 1)
    assert r.returncode == 0, r.stderr
    assert argv == "knowledge_debt"
    assert "WARN" in r.stderr and "did not land" in r.stderr
    assert "OUTSIDE THE LOOP" not in r.stderr


# ===========================================================================
# 4. CHECKPOINT
# ===========================================================================

@pytest.mark.parametrize("outside,writes", [("1", 0), ("0", 2), (None, 2)])
def test_checkpoint_helpers_write_nothing_outside_the_loop(td, outside, writes):
    calls = td / "calls"
    _exe(td / "scripts" / "loop-state-save.sh",
         f'#!/usr/bin/env bash\nprintf "%s\\n" "$*" >> {json.dumps(str(calls))}\n')
    prog = (f"set -euo pipefail\n{_function_source('_checkpoint_refresh')}\n"
            f"{_function_source('_checkpoint_update')}\n"
            "_checkpoint_refresh verify g-NEW-01\n"
            "_checkpoint_update g-NEW-01 --set intent_state=complete\n")
    env = {"CORE_ROOT": str(td), "NOW_ISO": "2026-01-01T00:00:00"}
    if outside is not None:
        env["CLOSE_OUTSIDE_LOOP"] = outside
    r = _run(prog, env, td)
    assert r.returncode == 0, r.stderr
    got = calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []
    assert len(got) == writes, got
    for line in got:
        assert line.startswith("update ") and "--if-goal g-NEW-01" in line, line


# ===========================================================================
# 5. NEXT
# ===========================================================================

def test_outside_loop_next_line_names_no_loop_phase_to_run():
    lines = _lines()
    nxt = _index(lines, lambda ln: "NEXT (outside the loop)" in ln, what="the outside-loop NEXT line")
    branch = next(i for i in range(nxt - 1, 0, -1) if lines[i].strip() and not lines[i].strip().startswith("#"))
    assert lines[branch].strip() == 'elif [[ "${CLOSE_OUTSIDE_LOOP:-0}" == "1" ]]; then', lines[branch]
    reducer = _index(lines, lambda ln: "NEXT: Phase 6 spark REQUIRED" in ln, nxt, "the reducer's NEXT line")
    assert lines[reducer - 1].strip() == "else", "the reducer's imperative must stay the chain's last branch"
    text = lines[nxt]
    assert "/encode-session" in text and "Do NOT invoke Skill(aspirations-spark)" in text
    assert "invoke Skill(aspirations-spark) BEFORE" not in text


# ===========================================================================
# 6. CLAIM
# ===========================================================================

def _claim_anchor_block() -> str:
    lines = _lines(CLAIM)
    start = _index(lines, lambda ln: ln.strip() == "local cp_mode", what="the claim's mode probe")
    cond = _index(lines, lambda ln: ln.lstrip().startswith('if [ -n "$asp_num" ]'), start, "the anchor condition")
    end = _index(lines, lambda ln: ln == "    fi", cond + 1, "the anchor block's fi")
    return "\n".join(lines[start:end + 1])


@pytest.mark.parametrize("mode,role,anchors", [
    ("autonomous", "", True), ("assistant", "", False), ("reader", "", False), ("", "", True),
    ("assistant", "worker", True), ("reader", "worker", True),   # a live worker Body anchors as before
])
def test_claim_anchors_a_checkpoint_only_for_the_loop(td, mode, role, anchors):
    calls = td / "init_calls"
    _exe(td / "scripts" / "session-mode-get.sh", f"#!/usr/bin/env bash\nprintf '%s\\n' {json.dumps(mode)}\n")
    _exe(td / "scripts" / "loop-state-save.sh",
         f'#!/usr/bin/env bash\nprintf "%s|%s\\n" "$*" "$(cat)" >> {json.dumps(str(calls))}\n')
    prog = (f"set -euo pipefail\nanchor() {{\n{_claim_anchor_block()}\n}}\n"
            'agent=agent-a goal_id=g-NEW-01 asp_num=NEW cp_goal="" SOURCE=world anchor\n')
    r = _run(prog, {"CORE_ROOT": str(td), "BODY_ROLE": role}, td)
    assert r.returncode == 0, r.stderr
    got = calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []
    if anchors:
        assert len(got) == 1 and got[0].startswith("init|") and '"goal_id":"g-NEW-01"' in got[0], got
    else:
        assert got == [], got
