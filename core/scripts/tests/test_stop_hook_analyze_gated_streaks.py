#!/usr/bin/env python3
"""Behaviour pin for stop-hook-analyze.sh's false-positive suppressor ().

THE DEFECT. The analyzer discards a BLOCK streak as a "sleep-cycle" when
world/loop-death-detections.jsonl holds no row for that agent inside the streak's
window. That inference is only valid for a BLOCK whose writer ALSO runs the
trailing-text detector (which is what appends the row). In stop-hook.sh exactly
one BLOCK writer does: the main path, whose line has no `gate=` field. The two
gate branches (`gate=worker-net`, `gate=stop-unfinished`) `exit 0` before the
detector, so a streak made of them can never have a row, and every such streak
was classed as a sleep-cycle. Measured on one worker box: 374 of 374 BLOCK lines
were `gate=worker-net`, 7 of 7 streaks (one of them 118 BLOCKs over 26 minutes)
were suppressed, and 0 of those sids had a ledger row.

THE SECOND CAUSE. The freshness gate dropped any streak whose last BLOCK was over
1h old, while the only caller (g-115-105) runs every 2.67h, so a run observed 37.5%
of the timeline.

g-115-13555 REPLACED THE EVIDENCE. The ledger's silence was never positive evidence (an absent, timed-out or failed
detector, or a text-end below its admission bar, leaves no row either), so a main-path streak is now suppressed only
when every BLOCK in it is followed by the hook's own `TTD verdict=tool` line; and every streak that reaches the
threshold is reported, where one per agent per run used to survive.

WHAT RUNS HERE. The LIVE script, copied into a throwaway project root next to the
live _paths.sh, so the real heredoc runs end to end and its warning file lands in
the tmp tree and never in a real agent dir. Nothing below carries a copy of the
analyzer's logic (a test with its own copy pins the copy, not the code).
"""
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

# guard-580: resolved BASH, never a hand-built ["bash", ...] argv.
from _bash_helpers import BASH  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = PROJECT_ROOT / "core" / "scripts"
ANALYZE_SH = SCRIPTS / "stop-hook-analyze.sh"
STOP_HOOK_SH = SCRIPTS / "stop-hook.sh"

AGENT = "alpha"
SID = "S1"
BASE = datetime(2026, 9, 5, 3, 45, 0)


def _ts(offset_sec: int, base: datetime = BASE) -> str:
    return (base + timedelta(seconds=offset_sec)).isoformat(timespec="seconds")


def _block(offset_sec: int, shape: str, sid: str = SID, base: datetime = BASE) -> str:
    """One BLOCK line in a shape stop-hook.sh really writes."""
    ts = _ts(offset_sec, base)
    if shape == "main":
        return f"{ts} BLOCK sid={sid} agent={AGENT} runner_token=T"
    if shape == "worker-net":
        return f"{ts} BLOCK gate=worker-net sid={sid} agent={AGENT} rail=skill"
    if shape == "stop-unfinished":
        return f"{ts} BLOCK gate=stop-unfinished sid={sid} agent={AGENT} remaining=2"
    raise AssertionError(shape)


def _streak(shape: str, n: int = 3, base: datetime = BASE, sid: str = SID) -> list:
    return [_block(i * 20, shape, sid=sid, base=base) for i in range(n)]


def _zone_env() -> dict:
    """The pytest process's TZ, for a scrubbed child env ().

    _recent() stamps naive local time in THIS process and the analyzer's freshness window reads its own
    datetime.now(), so a child that falls back to the system zone disagrees with the stamps by the zone
    offset whenever the two zones differ. With TZ unset there is nothing to pass: both read the system zone."""
    return {"TZ": os.environ["TZ"]} if "TZ" in os.environ else {}


def _run(tmp_path, log_lines, ledger_rows=None, freshness="0"):
    """Run the live analyzer in a throwaway project root; return (proc, warnings)."""
    root = tmp_path / "repo"
    (root / "core" / "scripts").mkdir(parents=True)
    shutil.copy(ANALYZE_SH, root / "core" / "scripts" / "stop-hook-analyze.sh")
    shutil.copy(SCRIPTS / "_paths.sh", root / "core" / "scripts" / "_paths.sh")
    shim = SCRIPTS / ".python-shim"
    if shim.is_dir():  # Windows only: _paths.sh finds python3 through it; the scrubbed PATH below has none ()
        shutil.copytree(shim, root / "core" / "scripts" / ".python-shim")
    session = root / "agents" / AGENT / "session"
    session.mkdir(parents=True)
    world = tmp_path / "world"
    world.mkdir()
    if ledger_rows is not None:
        (world / "loop-death-detections.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in ledger_rows), encoding="utf-8")
    log = tmp_path / "stop-hook.log"
    log.write_text("\n".join(log_lines) + "\n", encoding="utf-8")
    env = {
        "PATH": "/usr/bin:/bin:/usr/local/bin",
        "HOME": str(tmp_path),
        "LOG_PATH": str(log),
        "STORAGE_BACKEND": "local",
        "MIND_WORLD": str(world),
        **_zone_env(),
    }
    if freshness is not None:
        env["FRESHNESS_SEC"] = freshness
    # .as_posix(): bash silently strips the backslashes of a str(WindowsPath) (guard-581).
    proc = subprocess.run(
        [BASH, (root / "core" / "scripts" / "stop-hook-analyze.sh").as_posix()],
        env=env, capture_output=True, text=True, timeout=120,
    )
    out = session / "loop-stall-warnings.jsonl"
    warnings = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines() if x] if out.exists() else []
    return proc, warnings


def _row(offset_sec: int) -> dict:
    return {"timestamp": _ts(offset_sec), "agent": AGENT, "session_id": SID,
            "marker": "trailing_prose", "severity": "low", "ends_with_tool": "false"}


# --- the defect: a streak the ledger could never vouch for must not be suppressed ---

@pytest.mark.parametrize("shape", ["worker-net", "stop-unfinished"])
def test_gated_streak_with_no_ledger_row_is_reported_not_suppressed(tmp_path, shape):
    proc, warnings = _run(tmp_path, _streak(shape), ledger_rows=[])
    assert proc.returncode == 0, proc.stderr[-800:]
    assert "SUPPRESSED" not in proc.stdout, proc.stdout
    assert len(warnings) == 1, (proc.stdout, warnings)
    w = warnings[0]
    assert (w["sid"], w["consecutive_blocks"]) == (SID, 3)
    assert w["gates"] == [shape]


def test_gated_streak_is_reported_when_the_ledger_file_is_absent(tmp_path):
    proc, warnings = _run(tmp_path, _streak("worker-net"), ledger_rows=None)
    assert "SUPPRESSED" not in proc.stdout and len(warnings) == 1, (proc.stdout, warnings)


def test_one_gated_block_inside_a_main_path_streak_is_enough(tmp_path):
    log = [_block(0, "main"), _block(20, "worker-net"), _block(40, "main")]
    proc, warnings = _run(tmp_path, log, ledger_rows=[])
    assert "SUPPRESSED" not in proc.stdout and len(warnings) == 1, (proc.stdout, warnings)
    assert warnings[0]["gates"] == ["worker-net"]


# --- the controls (false-positive side): what the suppressor is FOR must still work ---
# : the evidence is the main path's own `TTD verdict=...` line, never a missing ledger row.

def _ttd(offset_sec: int, verdict: str, sid: str = SID, base: datetime = BASE) -> str:
    """The line stop-hook.sh writes after the trailing-text detector returns."""
    return f"{_ts(offset_sec, base)} TTD sid={sid} agent={AGENT} verdict={verdict}"


def _main_streak(verdicts, base: datetime = BASE, sid: str = SID) -> list:
    """One main-path BLOCK per verdict, each followed by its TTD line (None = the line is missing)."""
    out = []
    for i, v in enumerate(verdicts):
        out.append(_block(i * 20, "main", sid=sid, base=base))
        if v is not None:
            out.append(_ttd(i * 20 + 1, v, sid=sid, base=base))
    return out


def test_main_path_streak_with_a_tool_verdict_on_every_block_is_suppressed(tmp_path):
    proc, warnings = _run(tmp_path, _main_streak(["tool"] * 3), ledger_rows=[])
    assert "SUPPRESSED false-positive for alpha" in proc.stdout, proc.stdout
    assert warnings == []


@pytest.mark.parametrize("verdicts", [
    [None, None, None],               # an old log, or no detector: no line at all
    ["unknown"] * 3,                  # the detector was absent, timed out or failed
    ["text"] * 3,                     # a real text-end
    ["tool", "tool", None],           # one BLOCK the hook never vouched for
    ["tool", "tool", "unknown"],
    ["tool", "text", "tool"],
])
def test_main_path_streak_is_reported_unless_every_block_carries_a_tool_verdict(tmp_path, verdicts):
    proc, warnings = _run(tmp_path, _main_streak(verdicts), ledger_rows=[])
    assert "SUPPRESSED" not in proc.stdout and len(warnings) == 1, (verdicts, proc.stdout, warnings)
    assert "gates" not in warnings[0], "an ungated warning must keep its pre-fix shape"


def test_a_missing_ledger_row_is_no_longer_evidence_and_an_existing_one_is_not_consulted(tmp_path):
    """The two ledger cases the old suppressor split on. Neither moves the verdict now."""
    _, w_empty = _run(tmp_path / "a", _streak("main"), ledger_rows=[])
    assert len(w_empty) == 1, "no TTD line and no ledger row: reported, no longer suppressed"
    proc, w_tool = _run(tmp_path / "b", _main_streak(["tool"] * 3), ledger_rows=[_row(30)])
    assert "SUPPRESSED false-positive for alpha" in proc.stdout and w_tool == [], (
        "a ledger row is not consulted: the hook already folds severity=high into verdict=text")


def test_a_gate_tagged_block_in_the_streak_defeats_the_tool_verdicts(tmp_path):
    log = _main_streak(["tool", "tool"]) + [_block(40, "worker-net")]
    proc, warnings = _run(tmp_path, log, ledger_rows=[])
    assert "SUPPRESSED" not in proc.stdout and len(warnings) == 1, (proc.stdout, warnings)
    assert warnings[0]["gates"] == ["worker-net"]


def test_a_tool_verdict_for_another_sid_does_not_vouch_for_this_streak(tmp_path):
    log = _streak("main") + [_ttd(1, "tool", sid="OTHER"), _ttd(21, "tool", sid="OTHER"), _ttd(41, "tool", sid="OTHER")]
    proc, warnings = _run(tmp_path, log, ledger_rows=[])
    assert "SUPPRESSED" not in proc.stdout and len(warnings) == 1, (proc.stdout, warnings)


# --- every streak in the window is reported, once ( point 2) ---

def test_two_distinct_incidents_in_one_run_are_both_reported(tmp_path):
    later = BASE + timedelta(hours=1)
    log = _streak("worker-net") + _streak("worker-net", base=later, sid="S2")
    proc, warnings = _run(tmp_path, log, ledger_rows=[])
    assert [(w["sid"], w["first_block_ts"]) for w in warnings] == [
        (SID, BASE.isoformat(timespec="seconds")), ("S2", later.isoformat(timespec="seconds"))], (proc.stdout, warnings)
    assert proc.stdout.count("WROTE_AGENT: alpha") == 2, proc.stdout


def test_two_incidents_of_one_sid_split_by_the_window_are_both_reported(tmp_path):
    later = BASE + timedelta(hours=1)
    log = _streak("worker-net") + _streak("worker-net", base=later)
    proc, warnings = _run(tmp_path, log, ledger_rows=[])
    assert len(warnings) == 2, (proc.stdout, warnings)


def test_a_rerun_dedupes_every_recorded_streak_not_only_the_last(tmp_path):
    later = BASE + timedelta(hours=1)
    log = _streak("worker-net") + _streak("worker-net", base=later, sid="S2")
    _run(tmp_path, log, ledger_rows=[])
    root = tmp_path / "repo"
    again = subprocess.run(
        [BASH, (root / "core" / "scripts" / "stop-hook-analyze.sh").as_posix()],
        env={"PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(tmp_path), "LOG_PATH": str(tmp_path / "stop-hook.log"),
             "STORAGE_BACKEND": "local", "MIND_WORLD": str(tmp_path / "world"), "FRESHNESS_SEC": "0"},
        capture_output=True, text=True, timeout=120,
    )
    rows = (root / "agents" / AGENT / "session" / "loop-stall-warnings.jsonl").read_text(encoding="utf-8").splitlines()
    assert again.stdout.count("already recorded, skipping") == 2 and "WROTE_AGENT" not in again.stdout, again.stdout
    assert len(rows) == 2, rows


# --- the threshold and the ALLOW clear are unchanged ---

def test_two_gated_blocks_are_below_the_threshold(tmp_path):
    proc, warnings = _run(tmp_path, _streak("worker-net", n=2), ledger_rows=[])
    assert "no loop stalls detected" in proc.stdout and warnings == []


def test_a_same_sid_allow_clears_a_gated_streak(tmp_path):
    log = _streak("worker-net", n=2) + [f"{_ts(45)} ALLOW sid={SID} agent={AGENT}", _block(50, "worker-net")]
    proc, warnings = _run(tmp_path, log, ledger_rows=[])
    assert "no loop stalls detected" in proc.stdout and warnings == []


# --- the second cause: the freshness window must cover the caller's cadence ---

def _recent(hours_ago: float) -> list:
    return _streak("worker-net", base=datetime.now() - timedelta(hours=hours_ago))


def test_default_freshness_covers_the_sweep_interval(tmp_path):
    """ runs every 2.67h: a streak that ended 5h ago must still be seen."""
    proc, warnings = _run(tmp_path, _recent(5), ledger_rows=[], freshness=None)
    assert len(warnings) == 1, (proc.stdout, warnings)


def test_default_freshness_still_drops_a_days_old_streak(tmp_path):
    """The gate's own purpose is kept: a days-old streak in a long-lived log is not re-reported."""
    proc, warnings = _run(tmp_path, _recent(48), ledger_rows=[], freshness=None)
    assert "no loop stalls detected" in proc.stdout and warnings == []


def test_a_second_run_over_the_same_streak_writes_nothing_new(tmp_path):
    """The wider window re-reads a streak on every sweep; the write must dedupe on
    (sid, first_block_ts) or each sweep inside the window appends a copy and re-arms the filer."""
    log = _recent(5)
    first, w1 = _run(tmp_path, log, ledger_rows=[], freshness=None)
    assert len(w1) == 1 and "WROTE_AGENT: alpha" in first.stdout, (first.stdout, w1)
    # Same tmp tree, same log: run the analyzer again without clearing the warning file.
    root = tmp_path / "repo"
    again = subprocess.run(
        [BASH, (root / "core" / "scripts" / "stop-hook-analyze.sh").as_posix()],
        env={"PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(tmp_path), "LOG_PATH": str(tmp_path / "stop-hook.log"),
             "STORAGE_BACKEND": "local", "MIND_WORLD": str(tmp_path / "world"), **_zone_env()},
        capture_output=True, text=True, timeout=120,
    )
    rows = (root / "agents" / AGENT / "session" / "loop-stall-warnings.jsonl").read_text(encoding="utf-8").splitlines()
    assert "already recorded, skipping" in again.stdout and "WROTE_AGENT" not in again.stdout, again.stdout
    assert len(rows) == 1, rows


def test_freshness_env_override_still_narrows_the_window(tmp_path):
    proc, warnings = _run(tmp_path, _recent(5), ledger_rows=[], freshness="3600")
    assert "no loop stalls detected" in proc.stdout and warnings == []


# --- the coupling the fix rests on, pinned at the writer ---

def _block_emitters(src: str):
    """(payload, offset) of every `echo "$(date ...) BLOCK ..." >> "$LOG"` in stop-hook.sh."""
    pat = re.compile(r'echo "\$\(date \+%Y-%m-%dT%H:%M:%S\) (BLOCK[^"]*)" >> "\$LOG"')
    return [(m.group(1), m.start()) for m in pat.finditer(src)]


def test_exactly_one_block_writer_is_ungated_and_it_precedes_the_detector():
    """The suppressor may read a missing ledger row as 'sleep-cycle' ONLY for a BLOCK
    whose writer goes on to run the trailing-text detector. If a second ungated writer
    appears without detector coverage, its streaks are silently discarded again."""
    src = STOP_HOOK_SH.read_text(encoding="utf-8", errors="replace")
    emitters = _block_emitters(src)
    assert emitters, "found no BLOCK emitters in stop-hook.sh -- extractor drifted"
    detector_at = src.index('"$TTD_DETECTOR" --stop-hook')
    ungated = [(p, at) for p, at in emitters if not re.search(r"\sgate=", p)]
    assert len(ungated) == 1, f"ungated BLOCK writers: {[p for p, _ in ungated]}"
    assert ungated[0][1] < detector_at


def test_every_gated_block_writer_exits_before_the_detector_runs():
    src = STOP_HOOK_SH.read_text(encoding="utf-8", errors="replace")
    gated = [(p, at) for p, at in _block_emitters(src) if re.search(r"\sgate=", p)]
    assert gated, "no gated BLOCK writer found -- extractor drifted"
    for payload, at in gated:
        tail = src[at:]
        exit_at = tail.index("exit 0")
        assert "TTD_DETECTOR" not in tail[:exit_at], (
            f"gated writer {payload.split()[1]!r} reaches the detector before it exits -- "
            "the analyzer's gate-tag rule is now over-cautious and should be revisited")


def test_the_ttd_line_follows_the_detector_and_cannot_be_counted_as_a_turn_end():
    """: the analyzer's evidence is a line written AFTER the detector returns, and it must never
    carry the BLOCK or ALLOW word: both streak counters (stop-hook.sh inline, loop_exhaustion_fence.py
    TURN_END_VERDICTS) count lines holding those tokens, so a TTD line must stay invisible to them."""
    src = STOP_HOOK_SH.read_text(encoding="utf-8", errors="replace")
    m = re.search(r'echo "\$\(date \+%Y-%m-%dT%H:%M:%S\) (TTD [^"]*)" >> "\$LOG"', src)
    assert m, "no TTD writer found in stop-hook.sh -- extractor drifted"
    assert m.start() > src.index('"$TTD_DETECTOR" --stop-hook'), "the verdict is written before the detector ran"
    payload = " " + m.group(1) + " "
    assert " BLOCK " not in payload and " ALLOW " not in payload, payload
    assert "verdict=$_TTD_VERDICT" in payload


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
