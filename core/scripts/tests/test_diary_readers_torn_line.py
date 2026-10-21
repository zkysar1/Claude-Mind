""": the execution-diary readers that decoded strictly survive a torn UTF-8 line.

One diary line cut mid-codepoint (the bytes E2 80, then a newline) raised UnicodeDecodeError in
every reader that opened the file with encoding="utf-8" and no errors= argument, and a UnicodeDecodeError
is a ValueError, not an OSError, so the `except OSError` around those reads never caught it. The
readers fixed here: streak-break-reflector.py (_has_session_gap, _has_window_activity),
phase-wedge-check.py (last_diary_activity, and check_wedge through the shared phase-cost-report
loader), phase-cost-report.py (_load_markers) and skill-attribution.py (read_execution_diary). The
same defect was already fixed in execution-diary.py (g-115-12519, test_execution_diary_torn_line.py),
stranded-claim-sweep.py (g-115-12638) and utilization-feedback.py.

Every case is a MATCHED PAIR (outcome 1 of g-115-12214): the reader runs on the diary holding the torn
line and on a CONTROL holding the same rows minus that line, and the two readings must be equal. A
reader that "tolerated" the line by returning empty, or by skipping every row after it, would not
equal the control, so the equality is what makes the no-raise assertion mean something (guard-2435
on controls). The torn line always sits BEFORE the rows that decide the answer, so a reader that
stopped at it would be wrong too.

The fixture writer refuses any path outside tmp_path and no case patches a module global except
skill-attribution's own `_paths.agents_root`, on the module object that file bound itself (the
live-diary clobber that tore the lines was a test writing its fixture through a patched in-process
path, test_postcompact_restore_terminal_anchor.py, owned by g-115-11843; guard-7706). The reflector
is run with --dry-run: nothing in it can reach the daemon or a real queue.

Run: STORAGE_BACKEND=local python3 -m pytest core/scripts/tests/test_diary_readers_torn_line.py -q
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

SCRIPT_DIR = Path(__file__).resolve().parent
CORE_SCRIPTS = SCRIPT_DIR.parent
if str(CORE_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CORE_SCRIPTS))

# Two bytes of a three-byte codepoint, then the newline that ends the line: the exact shape
# measured at line 2 of the damaged diaries (and written by the  fixture).
TORN_LINE = b'{"entry_type":"note","content":"cut \xe2\x80'


def _import(mod_name: str, filename: str):
    """Load a hyphenated script by path (pattern from test_phase_cost_report_malformed_rows.py)."""
    spec = importlib.util.spec_from_file_location(mod_name, CORE_SCRIPTS / filename)
    assert spec is not None and spec.loader is not None, f"no spec for {filename}"
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _ts(day: int, hour: int, minute: int = 0) -> str:
    return f"2026-10-{day:02d}T{hour:02d}:{minute:02d}:00"


def _row(entry_type: str, ts: str, phase: str | None = None, goal: str = "g-fixture-01") -> bytes:
    rec = {"entry_type": entry_type, "timestamp": ts, "goal_id": goal,
           "content": f"{entry_type} {phase or ''}".strip()}
    if phase:
        rec["phase"] = phase
    return json.dumps(rec).encode("utf-8")


def _write_diary(agents_root: Path, name: str, lines: list[bytes]) -> Path:
    """Write <agents_root>/<name>/session/execution-diary.jsonl, and nowhere else."""
    session = agents_root / name / "session"
    session.mkdir(parents=True, exist_ok=True)
    diary = session / "execution-diary.jsonl"
    assert agents_root.resolve() in diary.resolve().parents, f"fixture path escaped tmp_path: {diary}"
    diary.write_bytes(b"\n".join(lines) + b"\n")
    return diary


def _pair(tmp_path: Path, rows: list[bytes], at: int = 1) -> tuple[Path, Path]:
    """Write the torn diary (TORN_LINE inserted at index `at`) and its control; return both.

    Each lives at <tmp_path>/agents/{torn,control}/session/execution-diary.jsonl. The positive
    control is asserted here so no case can pass because the fixture happened to decode.
    """
    agents = tmp_path / "agents"
    torn = _write_diary(agents, "torn", rows[:at] + [TORN_LINE] + rows[at:])
    control = _write_diary(agents, "control", rows)
    with pytest.raises(UnicodeDecodeError):
        torn.read_bytes().decode("utf-8")
    control.read_bytes().decode("utf-8")  # strict: raises if the control is damaged too
    return torn, control


def test_positive_control_fixture_is_undecodable_under_strict_utf8(tmp_path):
    # The pre-fix readers opened the file with encoding="utf-8" and no errors= argument. If the
    # fixture decoded cleanly, every case below would pass for the wrong reason.
    torn, control = _pair(tmp_path, [_row("decision", _ts(3, 9))])
    assert torn.read_bytes().count(b"\n") == control.read_bytes().count(b"\n") + 1


# --- streak-break-reflector.py ------------------------------------------------------------

@pytest.fixture(scope="module")
def reflector():
    return _import("sbr_torn_line_under_test", "streak-break-reflector.py")


# Continuous activity every hour across the window [06:00, 12:00]; the only row before the torn
# line is outside the window, so every in-window row is read AFTER the torn line.
_ACTIVE_ROWS = [_row("decision", _ts(3, 5))] + [
    _row("decision", _ts(3, h, 30)) for h in (6, 7, 8, 9, 10, 11)]
_WINDOW = (datetime(2026, 10, 3, 6), datetime(2026, 10, 3, 12))

# Two clusters 35 hours apart (the bravo catch-up shape): the torn line sits between the first two
# rows, and the gap that decides the answer is after it.
_GAP_ROWS = [_row("decision", _ts(3, 8, 5)), _row("decision", _ts(3, 8, 10)),
             _row("decision", _ts(4, 19, 55))]
_GAP_WINDOW = (datetime(2026, 10, 3, 8), datetime(2026, 10, 4, 20))


def test_has_window_activity_reads_past_the_torn_line(tmp_path, reflector):
    torn, control = _pair(tmp_path, _ACTIVE_ROWS)
    assert reflector._has_window_activity(*_WINDOW, torn.parent.parent) is True
    assert reflector._has_window_activity(*_WINDOW, control.parent.parent) is True
    # The other direction: a window with no row in it is still False, so True above is earned.
    later = (datetime(2026, 10, 9), datetime(2026, 10, 9, 12))
    assert reflector._has_window_activity(*later, torn.parent.parent) is False
    assert reflector._has_window_activity(*later, control.parent.parent) is False


def test_has_session_gap_reads_past_the_torn_line(tmp_path, reflector):
    for rows, window, expected in ((_ACTIVE_ROWS, _WINDOW, False), (_GAP_ROWS, _GAP_WINDOW, True)):
        torn, control = _pair(tmp_path / str(expected), rows)
        assert reflector._has_session_gap(*window, torn.parent.parent, 2.0) is expected
        assert reflector._has_session_gap(*window, control.parent.parent, 2.0) is expected


def _reflector_world(root: Path, with_canary: bool) -> Path:
    """<root>/world/aspirations.jsonl: a recurring MEDIUM goal, plus (pass 2) its recovered canary."""
    world = root / "world"
    world.mkdir(parents=True)
    goals = [{"id": "g-100-01", "title": "Recurring goal", "status": "pending",
              "priority": "MEDIUM", "recurring": True, "interval_hours": 4,
              "lastAchievedAt": "2026-10-04T20:00:00", "participants": ["agent"]}]
    if with_canary:
        goals.append({"id": "g-100-02", "title": "Investigate: streak-break g-100-01",
                      "status": "pending", "priority": "MEDIUM",
                      "origin_signal": "investigate:streak-break:g-100-01",
                      "created_at": "2026-10-03T08:00:00", "participants": ["agent"]})
    asp = {"id": "asp-100", "title": "Test asp", "status": "active", "priority": "MEDIUM",
           "goals": goals}
    (world / "aspirations.jsonl").write_text(json.dumps(asp) + "\n", encoding="utf-8")
    (world / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    return world


def _run_reflector(world: Path, agent_dir: Path):
    env = dict(os.environ)
    env.update({"MIND_WORLD": str(world), "MIND_AGENT": "alpha",
                "MIND_AGENT_DIR": str(agent_dir), "STORAGE_BACKEND": "local"})
    env.pop("MIND_SID", None)
    # --dry-run is load-bearing for safety, not for speed: without it a fixture that failed to
    # suppress a canary would file an Investigate through whatever daemon this box runs.
    return subprocess.run([sys.executable, str(CORE_SCRIPTS / "streak-break-reflector.py"),
                           "--agent", "alpha", "--dry-run"],
                          capture_output=True, encoding="utf-8", errors="replace",
                          timeout=60, env=env)


def _reflector_agent(diary: Path, signals: list[dict]) -> Path:
    """Complete the diary's agent dir (empty queues, optional streak-breaks log) and return it."""
    agent_dir = diary.parent.parent
    (agent_dir / "aspirations.jsonl").write_text("", encoding="utf-8")
    (agent_dir / "aspirations-archive.jsonl").write_text("", encoding="utf-8")
    if signals:
        log = agent_dir / "session" / "streak-breaks.jsonl"
        log.write_text("".join(json.dumps(s) + "\n" for s in signals), encoding="utf-8")
    return agent_dir


@pytest.fixture
def reflector_config(reflector):
    # The fixtures below assume the shipped knob values (test_streak_break_session_gap_resolve pins
    # the same 2.0): fail here, naming the knob, not as an unexplained stdout mismatch after a retune.
    assert reflector._load_session_gap_threshold() == 2.0
    assert reflector._load_contention_suppress() is True


def _dry_run_pair(tmp_path: Path, torn: Path, control: Path, signals: list[dict],
                  with_canary: bool) -> str:
    """Run the reflector once per diary, each with its own world; return the torn run's stdout."""
    results = {}
    for label, diary in (("torn", torn), ("control", control)):
        world = _reflector_world(tmp_path / "run" / label, with_canary)
        results[label] = _run_reflector(world, _reflector_agent(diary, signals))
    for label, res in results.items():
        assert res.returncode == 0, f"{label}: rc={res.returncode} {res.stderr[-600:]}"
        assert "Traceback" not in res.stderr, f"{label}: {res.stderr[-600:]}"
    assert results["torn"].stdout == results["control"].stdout
    return results["torn"].stdout


def test_reflector_run_survives_the_torn_line_in_pass_one(tmp_path, reflector_config):
    # Pass 1 reads the diary twice per signal: _has_session_gap, whose caller's except (ValueError,
    # TypeError) would swallow the decode error as "no gap", and _has_window_activity, which had no
    # guard and ended the run in a traceback before pass 2 ran.
    signal = {"timestamp": "2026-10-03T12:00:00", "goal_id": "g-100-01", "aspiration_id": "asp-100",
              "expected_interval_hours": 4, "actual_elapsed_hours": 6.0, "lateness_ratio": 1.5,
              "processed": False}
    torn, control = _pair(tmp_path, _ACTIVE_ROWS)
    out = _dry_run_pair(tmp_path, torn, control, [signal], with_canary=False)
    assert "1 contention-suppressed" in out, out


def test_reflector_run_survives_the_torn_line_in_pass_two(tmp_path, reflector_config):
    # Pass 2 (_auto_resolve_recovered_canaries) called _has_session_gap with no guard at all: the
    # traceback observed on a recurring close (main -> _auto_resolve_recovered_canaries ->
    # _has_session_gap -> read_text).
    torn, control = _pair(tmp_path, _GAP_ROWS)
    out = _dry_run_pair(tmp_path, torn, control, [], with_canary=True)
    assert "would auto-resolve canary g-100-02" in out, out
    assert "1 auto-resolved" in out, out


# --- phase-wedge-check.py and phase-cost-report.py ----------------------------------------

@pytest.fixture(scope="module")
def wedge():
    return _import("phase_wedge_check_torn_line_under_test", "phase-wedge-check.py")


@pytest.fixture(scope="module")
def pcr():
    return _import("phase_cost_report_torn_line_under_test", "phase-cost-report.py")


_NOW = datetime(2026, 10, 3, 12, 0, 0)

# A phase open 70 minutes with no later write: the frozen-diary wedge. The torn line comes
# before the phase_start that decides the verdict.
_WEDGE_ROWS = [_row("decision", _ts(3, 9)),
               _row("phase_start", _ts(3, 10, 50), "phase-0-precheck", goal="g-wedge-01")]
# The same open phase, but an ordinary write landed 15 minutes ago: the liveness veto applies.
_VETO_ROWS = _WEDGE_ROWS + [_row("decision", _ts(3, 11, 45))]


def test_wedge_check_still_flags_a_wedge_across_the_torn_line(tmp_path, wedge):
    # The verdict is "wedged" only if BOTH readers get through: _load_markers (via check_wedge's
    # first statement) and last_diary_activity (whose raise check_wedge turns into the quiet
    # "liveness_veto: unreadable" -> clean, which would hide a real wedge behind the torn line).
    torn, control = _pair(tmp_path, _WEDGE_ROWS)
    got_torn = wedge.check_wedge(torn, _NOW, 45.0)
    got_control = wedge.check_wedge(control, _NOW, 45.0)
    assert got_control["verdict"] == "wedged"
    assert got_torn == got_control
    assert got_torn["stuck_phase"] == "phase-0-precheck"


def test_wedge_check_liveness_veto_reads_past_the_torn_line(tmp_path, wedge):
    torn, control = _pair(tmp_path, _VETO_ROWS)
    got_torn = wedge.check_wedge(torn, _NOW, 45.0)
    got_control = wedge.check_wedge(control, _NOW, 45.0)
    assert got_control["liveness_veto"] == "recent_diary_write"
    assert got_torn == got_control
    assert wedge.last_diary_activity(torn, _NOW) == datetime(2026, 10, 3, 11, 45)
    assert wedge.last_diary_activity(control, _NOW) == datetime(2026, 10, 3, 11, 45)


def test_wedge_check_cli_exit_code_and_verdict_match_the_control(tmp_path):
    # The CLI reads the real clock, so the rows are dated relative to it: a phase opened three
    # hours ago with nothing after it, against a pinned 65-minute threshold.
    now = datetime.now().replace(microsecond=0)

    def ago(minutes: int) -> str:
        return (now - timedelta(minutes=minutes)).isoformat(timespec="seconds")

    torn, control = _pair(tmp_path, [
        _row("decision", ago(240)),
        _row("phase_start", ago(180), "phase-0-precheck", goal="g-wedge-01")])
    out = {}
    for label, diary in (("torn", torn), ("control", control)):
        env = dict(os.environ)
        env.update({"WEDGE_DIARY_PATH": str(diary), "WEDGE_STALE_MINUTES": "65",
                    "STORAGE_BACKEND": "local"})
        res = subprocess.run([sys.executable, str(CORE_SCRIPTS / "phase-wedge-check.py")],
                             capture_output=True, encoding="utf-8", errors="replace",
                             timeout=60, env=env)
        # exit 0 = wedged, 1 = clean, 2 = the detector itself failed, which recovery-gate.sh reads
        # as "no recovery": the torn line used to turn the first into the last.
        assert res.returncode == 0, f"{label}: rc={res.returncode} {res.stdout[-400:]}"
        out[label] = json.loads(res.stdout)
    assert out["torn"]["verdict"] == out["control"]["verdict"] == "wedged"
    assert out["torn"]["stuck_phase"] == out["control"]["stuck_phase"] == "phase-0-precheck"


_PCR_ROWS = [_row("phase_start", _ts(3, 9, 0), "phase-1-alpha", goal="g-pcr-01"),
             _row("phase_end", _ts(3, 9, 1), "phase-1-alpha", goal="g-pcr-01"),
             _row("phase_start", _ts(3, 9, 5), "phase-2-beta", goal="g-pcr-01"),
             _row("phase_end", _ts(3, 9, 6), "phase-2-beta", goal="g-pcr-01")]


def test_phase_cost_report_loader_reads_past_the_torn_line(tmp_path, pcr):
    # The torn line sits between a phase_start and its phase_end; it carries no marker, so the
    # four real markers must come back, in order, exactly as from the control.
    torn, control = _pair(tmp_path, _PCR_ROWS)

    def shape(markers):
        return [(m["entry_type"], m["phase"], m["goal_id"]) for m in markers]

    assert len(shape(pcr._load_markers(control))) == 4
    assert shape(pcr._load_markers(torn)) == shape(pcr._load_markers(control))


def test_phase_cost_report_cli_matches_the_control(tmp_path):
    torn, control = _pair(tmp_path, _PCR_ROWS)
    out = {}
    for label, diary in (("torn", torn), ("control", control)):
        env = dict(os.environ)
        env["STORAGE_BACKEND"] = "local"
        res = subprocess.run([sys.executable, str(CORE_SCRIPTS / "phase-cost-report.py"),
                              "--diary", str(diary), "--output", "json"],
                             capture_output=True, encoding="utf-8", errors="replace",
                             timeout=60, env=env)
        assert res.returncode == 0, f"{label}: rc={res.returncode} {res.stderr[-600:]}"
        assert "Traceback" not in res.stderr, f"{label}: {res.stderr[-600:]}"
        report = json.loads(res.stdout)
        for volatile in ("diary_path", "generated_at"):
            report.pop(volatile)
        out[label] = report
    assert out["control"]["pair_count"] == 2
    assert out["torn"] == out["control"]


# --- skill-attribution.py -------------------------------------------------------------------

def test_skill_attribution_reads_the_diary_past_the_torn_line(tmp_path, monkeypatch):
    sa = _import("skill_attribution_torn_line_under_test", "skill-attribution.py")
    import storage_backend
    agents = tmp_path / "agents"
    rows = [_row("phase_start", _ts(3, 9, 0), "phase-4-execute", goal="g-sa-01"),
            _row("phase_end", _ts(3, 9, 5), "phase-4-execute", goal="g-sa-01")]
    _pair(tmp_path, rows)  # writes agents/torn and agents/control, both under tmp_path
    # Patch the _paths object skill-attribution itself bound (so the patch cannot miss it), and
    # pin the backend: the fixture path is built from tmp_path above, never from either patch.
    monkeypatch.setattr(sa._paths, "agents_root", lambda: str(agents))
    monkeypatch.setattr(storage_backend, "get_backend", lambda: storage_backend.LocalBackend())
    got_control = sa.read_execution_diary("control")
    got_torn = sa.read_execution_diary("torn")
    assert [r["goal_id"] for r in got_control] == ["g-sa-01", "g-sa-01"]
    assert got_torn == got_control
