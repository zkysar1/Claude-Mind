"""A child that dies at start with 0xC0000142 leaves one line, and nothing else does."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import _spawn_failures as sf  # noqa: E402
from _bash_helpers import BASH  # noqa: E402
from gates import goal_duplication, uncommitted_work  # noqa: E402

DEAD_PID = 2 ** 22 + 3  # above the default Linux pid_max, and never a Windows pid (odd)


@pytest.fixture()
def log(tmp_path, monkeypatch):
    path = tmp_path / "logs" / "spawn-failures.jsonl"
    monkeypatch.setattr(sf, "LOG_PATH", path)
    return path


def _rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _exited(code):
    def run(*args, **kw):
        return subprocess.CompletedProcess(args[0], code, stdout="", stderr="")
    return run


@pytest.mark.parametrize("code", [sf.DLL_INIT_FAILED, sf.DLL_INIT_FAILED_SIGNED])
def test_the_spawn_failure_writes_one_line_naming_the_call(log, code):
    sf.note_child_exit(code, "some-gate", ["git", "log", "--max-count=5", "--name-only"])
    rows = _rows(log)
    assert len(rows) == 1
    assert rows[0]["caller"] == "some-gate"
    assert rows[0]["command"] == "git log --max-count=5"
    assert rows[0]["exit_code"] == code
    assert rows[0]["ts"][:2] == "20" and rows[0]["ts"][10] == "T"


@pytest.mark.parametrize("code", [0, 1, 128, 137, None, sf.DLL_INIT_FAILED + 1])
def test_any_other_exit_writes_nothing(log, code):
    sf.note_child_exit(code, "some-gate", ["git", "status"])
    assert not log.exists()


def test_a_real_child_that_exits_the_code_leaves_one_line_and_a_failing_one_none(log):
    if os.name != "nt":
        pytest.skip("a POSIX exit status holds 8 bits, so no child can exit with this code")
    stub = [sys.executable, "-c", f"import sys; sys.exit({sf.DLL_INIT_FAILED_SIGNED})"]
    child = subprocess.run(stub)
    assert child.returncode == sf.DLL_INIT_FAILED
    sf.note_child_exit(child.returncode, "stub", stub)
    assert len(_rows(log)) == 1

    failing = [sys.executable, "-c", "import sys; sys.exit(1)"]
    sf.note_child_exit(subprocess.run(failing).returncode, "stub", failing)
    assert len(_rows(log)) == 1


def test_the_line_says_whether_the_spawner_was_orphaned(log, monkeypatch):
    sf.note_child_exit(sf.DLL_INIT_FAILED, "live-parent", ["git"])
    monkeypatch.setattr(sf.os, "getppid", lambda: DEAD_PID)
    sf.note_child_exit(sf.DLL_INIT_FAILED, "dead-parent", ["git"])
    live, dead = _rows(log)
    assert live["parent_alive"] is True
    assert (dead["parent_pid"], dead["parent_alive"]) == (DEAD_PID, False)


def test_a_log_that_cannot_be_written_changes_nothing_for_the_caller(tmp_path, monkeypatch, capfd):
    monkeypatch.setattr(sf, "LOG_PATH", tmp_path)  # a directory: open() raises
    assert sf.note_child_exit(sf.DLL_INIT_FAILED, "some-gate", ["git"]) is None
    assert capfd.readouterr() == ("", "")


def test_the_log_keeps_its_newest_lines_when_it_outgrows_the_cap(log, monkeypatch):
    log.parent.mkdir(parents=True)
    log.write_text("".join(f'{{"ts": "2026-01-01T00:00:{i:02d}"}}\n' for i in range(60)),
                   encoding="utf-8")
    monkeypatch.setattr(sf, "_LOG_ROTATE_BYTES", 100)
    monkeypatch.setattr(sf, "_LOG_KEEP_LINES", 5)
    sf.note_child_exit(sf.DLL_INIT_FAILED, "some-gate", ["git"])
    rows = _rows(log)
    assert len(rows) == 6
    assert rows[0]["ts"].endswith(":55")
    assert rows[-1]["caller"] == "some-gate"


def test_per_day_counts_each_utc_date_and_skips_a_torn_line(tmp_path):
    log = tmp_path / "log.jsonl"
    log.write_text(
        '{"ts": "2026-11-05T23:59:59", "parent_alive": true}\n'
        '{"ts": "2026-11-06T00:00:01", "parent_alive": false}\n'
        '{"ts": "2026-11-06T00:00:02", "parent_alive": null}\n'
        '{"ts": "2026-11-0\n',
        encoding="utf-8")
    assert sf.per_day(log) == {"2026-11-05": {"total": 1, "parent_dead": 0},
                               "2026-11-06": {"total": 2, "parent_dead": 1}}


def test_the_wrapper_prints_the_rate_and_says_when_there_is_no_log(tmp_path):
    log = tmp_path / "log.jsonl"
    log.write_text('{"ts": "2026-11-06T00:00:01", "parent_alive": false}\n', encoding="utf-8")

    def run(path):
        return subprocess.run([BASH, (SCRIPTS / "spawn-failures.sh").as_posix(),
                               "--log", path.as_posix()],
                              capture_output=True, text=True, timeout=120)

    seeded = run(log)
    assert seeded.returncode == 0, seeded.stderr
    assert "2026-11-06  1  (parent dead: 1)" in seeded.stdout
    assert "total  1" in seeded.stdout

    absent = run(tmp_path / "none.jsonl")
    assert absent.returncode == 0, absent.stderr
    assert "no log at" in absent.stdout


def test_the_uncommitted_gate_records_a_spawn_failure_and_still_fails_open(log, monkeypatch, tmp_path):
    monkeypatch.setattr(uncommitted_work.subprocess, "run", _exited(sf.DLL_INIT_FAILED))
    assert uncommitted_work.get_dirty_framework_files(tmp_path) == []
    assert [r["caller"] for r in _rows(log)] == ["uncommitted-gate"]
    assert _rows(log)[0]["command"] == "git status"


def test_the_uncommitted_gate_records_nothing_for_an_ordinary_git_error(log, monkeypatch, tmp_path):
    monkeypatch.setattr(uncommitted_work.subprocess, "run", _exited(128))
    assert uncommitted_work.get_dirty_framework_files(tmp_path) == []
    assert not log.exists()


def test_the_duplication_gate_records_a_spawn_failure_and_still_skips(log, monkeypatch, tmp_path):
    monkeypatch.setattr(goal_duplication.subprocess, "run", _exited(sf.DLL_INIT_FAILED))
    check = goal_duplication._check_git_log({"title": "t"}, ["core/a.py"], tmp_path)
    assert check["passed"] is True
    assert str(sf.DLL_INIT_FAILED) in check["reason"]
    assert [(r["caller"], r["command"]) for r in _rows(log)] == [
        ("goal-duplication-gate", "git log --max-count=3000")]


def test_the_duplication_gate_records_nothing_for_an_ordinary_git_error(log, monkeypatch, tmp_path):
    monkeypatch.setattr(goal_duplication.subprocess, "run", _exited(128))
    check = goal_duplication._check_git_log({"title": "t"}, ["core/a.py"], tmp_path)
    assert check["passed"] is True
    assert not log.exists()
