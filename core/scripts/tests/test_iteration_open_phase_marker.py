"""iteration-open --phase-marker: the loop's phase-0 start marker (item 368).

The loop digest's Phase 0-1 used to open with a hand-typed call,
`execution-diary.sh phase-start phase-0-precheck`, before iteration-open.sh. The
flag moves that row into iteration-open itself. What these pin:

  * the row is the one the diary CLI writes -- same keys, same values, same key
    order, same side effects -- because both go through execution-diary.py's
    `write_phase_marker` (a subprocess test against the real writer);
  * it is written once per iteration: a re-run that finds its own start still open
    writes none, while a closed, stale or other-phase start is written again;
  * a write that fails is REPORTED (stderr crumb, PHASE MARKER line, the
    `phase_marker` key) and never stops the entry;
  * only the flagged entry run writes it, and the digest is the one caller that
    passes the flag.

Every stage runner is injected and every diary is a tmp file; nothing here touches
a live agent.
"""
import importlib.util
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS = Path(__file__).resolve().parent.parent
ROOT = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))

_spec = importlib.util.spec_from_file_location("iteration_open_pm", SCRIPTS / "iteration-open.py")
io_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(io_mod)

NOW = datetime(2026, 12, 20, 12, 0, 0)


def _row(kind, phase, minutes_ago, goal=None):
    r = {"entry_type": kind, "phase": phase,
         "timestamp": (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S"),
         "content": f"{kind} {phase}"}
    if goal:
        r["goal_id"] = goal
    return r


def _fake_diary(path, rows=(), fail=None, observer=False):
    """A stand-in for the execution-diary module: its DIARY_PATH and its writer."""
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    calls = []

    def write_phase_marker(kind, phase, iteration=None, goal_id=None, note=None):
        calls.append((kind, phase, iteration, goal_id, note))
        if fail:
            raise fail
        if observer:
            return None
        entry = {"entry_type": kind, "phase": phase,
                 "timestamp": NOW.strftime("%Y-%m-%dT%H:%M:%S"),
                 "content": f"{kind} {phase}"}
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
        return entry

    return SimpleNamespace(DIARY_PATH=path, write_phase_marker=write_phase_marker), calls


def _runner(argv, timeout):
    if argv[0] == "goal-selector.sh":
        return 0, "[]", 5, None
    return 0, json.dumps({"findings": [], "blind": []}), 5, None


# --- the row is the CLI's row -------------------------------------------------

def _sandbox(tmp_path, name):
    base = tmp_path / name
    agent = base / "agent-x"
    (agent / "session").mkdir(parents=True)
    (base / "world").mkdir()
    (base / "meta").mkdir()
    # A phase_start of any phase but phase-4 clears this sentinel; both writers must.
    (agent / "session" / "execute-in-flight").write_text("x", encoding="utf-8")
    env = dict(os.environ, MIND_AGENT="agent-x", MIND_AGENT_DIR=str(agent),
               MIND_WORLD=str(base / "world"), MIND_META=str(base / "meta"))
    for k in ("MIND_SID", "BODY_ROLE"):
        env.pop(k, None)
    return agent, env


def _lines(agent):
    p = agent / "session" / "execution-diary.jsonl"
    return [l for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def _shape(line):
    d = json.loads(line)
    ts = d.pop("timestamp")
    return line.replace(ts, "<ts>"), d


def test_the_row_is_byte_for_byte_the_one_the_diary_cli_writes(tmp_path):
    cli_agent, cli_env = _sandbox(tmp_path, "cli")
    r = subprocess.run([sys.executable, str(SCRIPTS / "execution-diary.py"),
                        "phase-start", "phase-0-precheck"],
                       env=cli_env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr

    io_agent, io_env = _sandbox(tmp_path, "io")
    code = ("import importlib.util, json, sys; sys.path.insert(0, sys.argv[1]);"
            "s = importlib.util.spec_from_file_location('io', sys.argv[1] + '/iteration-open.py');"
            "m = importlib.util.module_from_spec(s); s.loader.exec_module(m);"
            "print(json.dumps(m._phase_marker()))")
    r2 = subprocess.run([sys.executable, "-c", code, str(SCRIPTS)],
                        env=io_env, capture_output=True, text=True, timeout=60)
    assert r2.returncode == 0, r2.stderr
    assert json.loads(r2.stdout.strip().splitlines()[-1])["status"] == "written", r2.stdout
    # The marker writes nothing to stdout but the caller's own print: the diary's
    # "ok:" line must not leak into iteration-open's report (or its --json).
    assert "ok:" not in r2.stdout

    cli_lines, io_lines = _lines(cli_agent), _lines(io_agent)
    assert len(cli_lines) == len(io_lines) == 1
    cli_text, cli_row = _shape(cli_lines[0])
    io_text, io_row = _shape(io_lines[0])
    assert io_text == cli_text, (io_text, cli_text)
    assert io_row == cli_row == {"entry_type": "phase_start", "phase": "phase-0-precheck",
                                 "content": "phase_start phase-0-precheck"}
    # goal-less, as the hand call was: the goal-keyed readers (skill-attribution, the
    # strategic-scan close counter, the close-tail readers) skip it exactly as before.
    assert "goal_id" not in io_row and "iteration" not in io_row
    for agent in (cli_agent, io_agent):
        assert not (agent / "session" / "execute-in-flight").exists()


def test_a_real_rerun_in_the_same_iteration_writes_no_second_start(tmp_path):
    agent, env = _sandbox(tmp_path, "rerun")
    code = ("import importlib.util, json, sys; sys.path.insert(0, sys.argv[1]);"
            "s = importlib.util.spec_from_file_location('io', sys.argv[1] + '/iteration-open.py');"
            "m = importlib.util.module_from_spec(s); s.loader.exec_module(m);"
            "print(json.dumps([m._phase_marker()['status'], m._phase_marker()['status']]))")
    r = subprocess.run([sys.executable, "-c", code, str(SCRIPTS)],
                       env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout.strip().splitlines()[-1]) == ["written", "already-open"]
    assert len(_lines(agent)) == 1


# --- once per iteration -------------------------------------------------------

def test_a_start_still_open_from_this_iteration_is_not_written_again(tmp_path):
    diary, calls = _fake_diary(tmp_path / "d.jsonl", [
        _row("phase_end", "phase-12-productivity", 9, goal="g-1-1"),
        _row("phase_start", "phase-0-precheck", 4),
        {"entry_type": "finding", "content": "a breadcrumb between", "timestamp": "x"},
    ])
    got = io_mod._phase_marker(diary=diary, now=NOW)
    assert got["status"] == "already-open" and calls == []


@pytest.mark.parametrize("rows", [
    [],                                                           # empty diary
    [_row("phase_end", "phase-12-productivity", 2, goal="g-1-1")],  # last iteration closed
    [_row("phase_start", "phase-0-precheck", 3),
     _row("phase_end", "phase-0-precheck", 1)],                   # this start was closed
    [_row("phase_start", "phase-0-precheck", 20)],                # left by an entry that died
    [_row("phase_start", "phase-0-precheck", 3, goal="g-1-1")],   # not the loop's goal-less row
    [_row("phase_start", "phase-2-select", 1)],                   # another phase is open
])
def test_any_other_newest_marker_gets_a_fresh_start(tmp_path, rows):
    diary, calls = _fake_diary(tmp_path / "d.jsonl", rows)
    got = io_mod._phase_marker(diary=diary, now=NOW)
    assert got["status"] == "written" and calls == [("phase_start", "phase-0-precheck",
                                                     None, None, None)]


def test_an_absent_diary_gets_a_start(tmp_path):
    diary, calls = _fake_diary(tmp_path / "d.jsonl")
    (tmp_path / "d.jsonl").unlink()
    assert io_mod._phase_marker(diary=diary, now=NOW)["status"] == "written"


def test_the_tail_read_finds_an_open_start_past_a_long_diary(tmp_path):
    big = [{"entry_type": "finding", "content": "y" * 400, "timestamp": "x"}] * 400
    diary, calls = _fake_diary(tmp_path / "d.jsonl",
                               big + [_row("phase_start", "phase-0-precheck", 2)])
    assert (tmp_path / "d.jsonl").stat().st_size > io_mod._DIARY_TAIL_BYTES
    assert io_mod._phase0_open_at(tmp_path / "d.jsonl", NOW) is not None
    assert io_mod._phase_marker(diary=diary, now=NOW)["status"] == "already-open"


# --- a failure is reported, never silent --------------------------------------

def test_a_failed_write_is_reported_and_the_entry_still_runs(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("BODY_ROLE", "worker")  # no verdict, no ledger: the line alone
    diary, calls = _fake_diary(tmp_path / "d.jsonl", fail=OSError("disk full"))
    marker = io_mod._phase_marker(diary=diary, now=NOW)
    assert marker["status"] == "failed" and "disk full" in marker["error"]
    err = capsys.readouterr().err
    assert "phase-0-precheck start marker NOT written" in err

    assert io_mod.run(runner=_runner, md_path=str(tmp_path / "none.md"), marker=marker) == 0
    out = capsys.readouterr().out
    line = next(l for l in out.splitlines() if l.startswith("PHASE MARKER:"))
    assert "NOT written" in line and "disk full" in line
    assert "execution-diary.sh phase-start phase-0-precheck" in line
    assert out.rstrip().splitlines()[-1].startswith("[iteration-open] NEXT ACTION REQUIRED:")

    io_mod.run(as_json=True, runner=_runner, md_path=str(tmp_path / "none.md"), marker=marker)
    assert json.loads(capsys.readouterr().out)["phase_marker"] == marker


def test_a_writer_that_cannot_load_is_a_failure_not_a_skip(monkeypatch):
    def boom():
        raise RuntimeError("MIND_AGENT not set")
    monkeypatch.setattr(io_mod, "_load_diary", boom)
    got = io_mod._phase_marker(now=NOW)
    assert got["status"] == "failed" and "MIND_AGENT" in got["error"]


def test_an_observer_drop_is_named(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("BODY_ROLE", "worker")
    diary, _ = _fake_diary(tmp_path / "d.jsonl", observer=True)
    marker = io_mod._phase_marker(diary=diary, now=NOW)
    assert marker == {"status": "observer"}
    io_mod.run(runner=_runner, md_path=str(tmp_path / "none.md"), marker=marker)
    assert "PHASE MARKER: not written -- this session is an observer" in capsys.readouterr().out


def test_a_written_marker_adds_no_line_and_a_run_without_the_flag_no_key(tmp_path, capsys,
                                                                         monkeypatch):
    monkeypatch.setenv("BODY_ROLE", "worker")
    io_mod.run(runner=_runner, md_path=str(tmp_path / "none.md"),
               marker={"status": "written", "at": "t"})
    assert "PHASE MARKER" not in capsys.readouterr().out
    io_mod.run(as_json=True, runner=_runner, md_path=str(tmp_path / "none.md"))
    assert "phase_marker" not in json.loads(capsys.readouterr().out)


# --- only the flagged entry run writes it --------------------------------------

def _main(monkeypatch, argv, run=None):
    calls, seen = [], []
    monkeypatch.setattr(io_mod, "_phase_marker", lambda: calls.append(1) or {"status": "written"})
    monkeypatch.setattr(io_mod, "run", run or (lambda **kw: seen.append(kw.get("marker")) or 0))
    monkeypatch.setattr(io_mod, "dry_run", lambda **kw: 0)
    monkeypatch.setattr(sys, "argv", ["iteration-open.py", *argv])
    return io_mod.main(), calls, seen


def test_the_flag_writes_once_before_the_run_and_hands_it_the_result(monkeypatch):
    rc, calls, seen = _main(monkeypatch, ["--apply", "--phase-marker"])
    assert rc == 0 and calls == [1] and seen == [{"status": "written"}]


@pytest.mark.parametrize("argv", [["--apply"], ["--apply", "--phase-marker", "--dry-run"]])
def test_no_flag_or_a_dry_run_writes_none(monkeypatch, argv):
    rc, calls, _ = _main(monkeypatch, argv)
    assert rc == 0 and calls == []


def test_a_run_that_raises_after_the_marker_still_reports_it(monkeypatch, capsys):
    def raising(**kw):
        raise ValueError("stage registry broke")
    rc, calls, _ = _main(monkeypatch, ["--apply", "--phase-marker", "--json"], run=raising)
    assert rc == 0 and calls == [1]
    assert json.loads(capsys.readouterr().out)["phase_marker"] == {"status": "written"}


# --- the digest is the one caller that passes the flag --------------------------

def test_the_digest_opens_phase_0_with_the_flag_and_no_hand_start():
    digest = (ROOT / "core" / "config" / "aspirations-loop-digest.md").read_text(encoding="utf-8")
    assert digest.count("iteration-open.sh --apply --phase-marker") == 1
    assert "phase-start phase-0-precheck" not in digest
    assert digest.count("phase-end phase-0-precheck") == 1, "the end stays with the model"
    skill = (ROOT / ".claude" / "skills" / "aspirations-precheck" / "SKILL.md").read_text(
        encoding="utf-8")
    assert "--phase-marker" not in skill, (
        "the precheck skill's own iteration-open call must not write a second start")
