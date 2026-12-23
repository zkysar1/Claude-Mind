"""felt-sense-record.py: felt-sense-checkin Phase 8 as one call.

The skill used to type four steps by hand: the tick stamp, a mkdir, a
`date`-built report name and a hand-built agent-relative journal path. These
tests pin what the script took over: fresh-eyes-record-tick.sh is called with
exactly the slot the cadence gate reads and stays the only writer of it, both
paths come from one clock read in the exact shape the skill built, a failed
stamp is named first, in the last line and in the exit code, and never skips
the steps after it.

Hermetic: the tick is an injected runner and the agent dir is tmp_path. No
test launches fresh-eyes-record-tick.sh or writes working memory.
"""
from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_DIR = PROJECT_ROOT / "core" / "scripts"
WRAPPER = SCRIPT_DIR / "felt-sense-record.sh"
SKILL = PROJECT_ROOT / ".claude" / "skills" / "felt-sense-checkin" / "SKILL.md"
RATIONALE = PROJECT_ROOT / "core" / "config" / "rationale" / "felt-sense-record-tick.md"
sys.path.insert(0, str(SCRIPT_DIR))
from _bash_helpers import BASH  # noqa: E402  (guard-580: never a bare "bash")

NOW = datetime(2026, 12, 20, 9, 5, 7)


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, str(SCRIPT_DIR / filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def fsr():
    return _load("felt_sense_record_under_test", "felt-sense-record.py")


class Tick:
    """Stands in for fresh-eyes-record-tick.sh: records each call, answers rc."""

    def __init__(self, rc=0, out="fresh-eyes-record-tick: wrote ...", err=""):
        self.rc, self.out, self.err = rc, out, err
        self.calls = []

    def __call__(self, argv):
        self.calls.append(list(argv))
        return self.rc, self.out, self.err


def _plain(script, *args):
    return [str(script), *args]


def test_slot_is_the_cadence_gates_slot(fsr):
    gate = _load("felt_sense_cadence_check_for_slot", "felt-sense-cadence-check.py")
    assert fsr.SLOT == gate.SLOT_NAME == "last_felt_sense_checkin"


def test_paths_match_the_hand_built_shapes(fsr, tmp_path):
    drained, report, journal = fsr.paths("zeta", tmp_path / "agents" / "zeta", NOW)
    assert drained == tmp_path / "agents" / "zeta" / "temp" / "drained"
    # The skill's `date +%Y-%m-%dT%H-%M-%S`: hyphens, never colons, zero padded.
    assert report.name == "felt-sense-2026-12-20T09-05-07.md"
    assert re.fullmatch(r"felt-sense-\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d\.md", report.name)
    assert report.parent == drained
    # Agent-relative: the agent name first, never an agents/ prefix.
    assert journal == "zeta/journal/2026/12/2026-12-20.md"
    assert not journal.startswith("agents/")


def test_one_clock_read_feeds_both_paths(fsr, tmp_path):
    late = datetime(2026, 1, 1, 0, 0, 0)  # a day and month boundary
    _, report, journal = fsr.paths("a", tmp_path, late)
    assert report.name == "felt-sense-2026-01-01T00-00-00.md"
    assert journal == "a/journal/2026/01/2026-01-01.md"


def test_stamp_ok_prints_three_lines_and_exits_0(fsr, tmp_path):
    tick = Tick()
    code, lines = fsr.record("zeta", tmp_path, NOW, tick, _plain)
    assert code == 0, lines
    assert tick.calls == [[str(SCRIPT_DIR / "fresh-eyes-record-tick.sh"),
                           "last_felt_sense_checkin"]]
    assert lines[0] == "stamp: ok"
    assert lines[1].startswith("report: ") and lines[1].endswith(
        "temp/drained/felt-sense-2026-12-20T09-05-07.md")
    assert lines[2] == "journal_file: zeta/journal/2026/12/2026-12-20.md"
    assert lines[3] == "felt-sense-record: exit 0 (the stamp landed)"
    assert len(lines) == 4
    assert (tmp_path / "temp" / "drained").is_dir()


def test_failed_stamp_is_named_and_never_skips_the_later_steps(fsr, tmp_path):
    tick = Tick(rc=1, out="", err="fresh-eyes-record-tick: ERROR — readback ... silent write failure")
    code, lines = fsr.record("zeta", tmp_path, NOW, tick, _plain)
    assert code == 1, lines
    assert lines[0].startswith("stamp: FAILED (rc=1: fresh-eyes-record-tick: ERROR"), lines
    assert "last_felt_sense_checkin was not written" in lines[0]
    # The report and journal steps still run after a failed stamp, as before.
    assert (tmp_path / "temp" / "drained").is_dir()
    assert any(ln.startswith("report: ") and ln.endswith("felt-sense-2026-12-20T09-05-07.md")
               for ln in lines)
    assert "journal_file: zeta/journal/2026/12/2026-12-20.md" in lines
    # ... but nothing reads as success: the last line says the stamp did not land.
    assert lines[-1].startswith("felt-sense-record: exit 1 (the stamp did NOT land")
    assert not any(ln == "stamp: ok" for ln in lines)


def test_tick_that_could_not_run_is_a_failed_stamp(fsr, tmp_path):
    code, lines = fsr.record("zeta", tmp_path, NOW, Tick(rc=None, out="", err="timed out"),
                             _plain)
    assert code == 1 and lines[0].startswith("stamp: FAILED (rc=None: timed out)"), lines


def test_mkdir_failure_is_exit_3_and_named(fsr, tmp_path):
    (tmp_path / "temp").write_text("a file where the dir should be", encoding="utf-8")
    code, lines = fsr.record("zeta", tmp_path, NOW, Tick(), _plain)
    assert code == 3, lines
    assert lines[0] == "stamp: ok"
    assert lines[1].startswith("drained: FAILED"), lines
    assert "journal_file: zeta/journal/2026/12/2026-12-20.md" in lines
    assert lines[-1].startswith("felt-sense-record: exit 3")


def test_stamp_failure_outranks_mkdir_failure(fsr, tmp_path):
    (tmp_path / "temp").write_text("x", encoding="utf-8")
    code, lines = fsr.record("zeta", tmp_path, NOW, Tick(rc=1, err="no"), _plain)
    assert code == 1 and lines[1].startswith("drained: FAILED"), lines


def test_no_agent_bound_prints_no_path(fsr):
    tick = Tick()
    code, lines = fsr.record("", None, NOW, tick, _plain)
    assert code == 2 and len(tick.calls) == 1, lines
    assert "report: unavailable (no agent bound: MIND_AGENT unset)" in lines
    assert not any("felt-sense-2026" in ln for ln in lines)
    code, _ = fsr.record("", None, NOW, Tick(rc=1, err="no"), _plain)
    assert code == 1


def test_main_prints_lines_and_returns_code(fsr, tmp_path, monkeypatch, capsys):
    import _paths
    monkeypatch.setattr(_paths, "AGENT_NAME", "zeta")
    monkeypatch.setattr(_paths, "AGENT_DIR", tmp_path)
    tick = Tick(rc=1, err="no")
    assert fsr.main([], run=tick, now=NOW, bash_cmd=_plain) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("stamp: FAILED") and out[-1].startswith("felt-sense-record: exit 1")


def test_any_argument_is_refused_before_the_stamp(fsr, capsys):
    tick = Tick()
    assert fsr.main(["--help"], run=tick, now=NOW, bash_cmd=_plain) == 2
    assert tick.calls == []
    assert "takes no arguments" in capsys.readouterr().err


def test_wrapper_execs_the_script():
    assert os.access(WRAPPER, os.X_OK)
    body = WRAPPER.read_text(encoding="utf-8")
    assert 'exec python3 "$CORE_ROOT/scripts/felt-sense-record.py" "$@"' in body
    assert subprocess.run([BASH, "-n", WRAPPER.as_posix()], capture_output=True,
                          timeout=30).returncode == 0


def test_skill_phase_8_calls_the_script_and_the_history_moved():
    skill = SKILL.read_text(encoding="utf-8")
    phase = skill.split("## Phase 8: Record the Tick", 1)[1].split("## Relationship", 1)[0]
    assert "Bash: bash core/scripts/felt-sense-record.sh" in phase
    assert "fresh-eyes-record-tick.sh" in phase and "last_felt_sense_checkin" in phase
    assert "cat <<'JSON' | bash core/scripts/journal-add.sh" in phase
    assert "felt-sense-{YYYY-MM-DDTHH-MM-SS}.md" in phase  # vlc ritual-report-path-timestamped
    assert "mkdir -p" not in phase and "date +%Y" not in phase
    assert "core/config/rationale/felt-sense-record-tick.md" in phase
    rationale = RATIONALE.read_text(encoding="utf-8")
    for case in ("g-001-189", "g-115-3320", "g-115-5880", "g-115-3496", "g-335-311", "rb-130"):
        assert case in rationale and case not in phase, case
