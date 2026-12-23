"""work-alignment.py check --reset-alignment --program (LLM-reduction item 443).

Select's Self-Alignment Check made three fixed calls on every fire:
loop-state-bump-counters.py --reset-alignment, work-alignment.sh check, and
world-cat.sh program.md. The two flags fold the first and last into the check, in
the same order. Pins: without the flags the output and exit code are what they
were; the reset goes through the counter's single writer (never written here) and
is reported with its own rc, and since that writer exits 0 on every failure,
`applied` is true only on its own "reset-alignment applied" line; a failed reset
or program read never changes check's exit code or skips the rest; an unread
program is `program_error`, never empty text. Every subprocess is an injected
runner, so no daemon or working memory is reached.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
REPO = SCRIPTS.parent.parent
SCRIPT = SCRIPTS / "work-alignment.py"

SELF = """---
name: test
---
# Self

1. **Log analysis across every layer**
"""
TODAY_KEYS = ["self_priorities", "covered_priorities", "uncovered_priorities", "hours_since_novel_goal",
              "recurring_ratio", "active_aspiration_count", "goal_category_distribution",
              "config_thresholds", "sprint_scope"]


@pytest.fixture()
def wa(monkeypatch, tmp_path):
    sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location("work_alignment_reset_program_under_test", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    self_md = tmp_path / "self.md"
    self_md.write_text(SELF, encoding="utf-8")
    monkeypatch.setattr(mod, "SELF_PATH", self_md)
    world = tmp_path / "aspirations.jsonl"
    world.write_text("", encoding="utf-8")
    monkeypatch.setattr(mod, "ASP_PATH", world)
    monkeypatch.setattr(mod, "ASP_ARCHIVE_PATH", tmp_path / "aspirations-archive.jsonl")
    import _fresh_read
    monkeypatch.setattr(_fresh_read, "refresh_for_read", lambda *a, **k: None)
    return mod


def runner(calls, reset=(0, "", "[loop-state-bump-counters] reset-alignment applied"),
           program=(0, "# Program\nWhy this world exists.\n", "")):
    """Queues answer []; the reset and the program read answer as given (an Exception is raised)."""
    def run(cmd):
        calls.append([str(c) for c in cmd])
        joined = " ".join(str(c) for c in cmd)
        if "loop-state-bump-counters.py" in joined:
            answer = reset
        elif "world-cat.sh" in joined:
            answer = program
        else:
            answer = (0, "[]", "")
        if isinstance(answer, Exception):
            raise answer
        return answer
    return run


def kinds(calls):
    out = []
    for c in calls:
        j = " ".join(c)
        out.append("reset" if "loop-state-bump-counters" in j else "program" if "world-cat" in j else "queue")
    return out


def check(wa, capsys, run, **flags):
    """(parsed output, raw stdout, exit code)."""
    ns = argparse.Namespace(ranked_goals=None, recurring=None, **flags)
    code = 0
    try:
        wa.cmd_check(ns, run=run)
    except SystemExit as e:
        code = e.code
    raw = capsys.readouterr().out
    return json.loads(raw), raw, code


# ------------------------------------------------------------------ no flags: unchanged

@pytest.mark.parametrize("flags", [{}, {"reset_alignment": False, "program": False}])
def test_without_the_flags_the_output_is_todays_and_nothing_else_runs(wa, capsys, flags):
    calls = []
    out, raw, code = check(wa, capsys, runner(calls), **flags)
    assert code == 0 and list(out) == TODAY_KEYS
    assert raw == json.dumps(out, indent=2, ensure_ascii=False) + "\n"
    assert kinds(calls) == ["queue", "queue"]


@pytest.mark.parametrize("flags", [{}, {"reset_alignment": False, "program": False}])
def test_without_the_flags_a_missing_self_prints_todays_error_and_exits_1(wa, capsys, monkeypatch,
                                                                         tmp_path, flags):
    monkeypatch.setattr(wa, "SELF_PATH", tmp_path / "absent.md")
    calls = []
    _out, raw, code = check(wa, capsys, runner(calls), **flags)
    assert code == 1
    assert raw == json.dumps({"error": "Self not found at <agent>/self.md"}, indent=2) + "\n"
    assert calls == []


def test_without_the_flags_a_check_crash_still_raises(wa, monkeypatch):
    monkeypatch.setattr(wa, "check_result", lambda args, run: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        wa.cmd_check(argparse.Namespace(ranked_goals=None, recurring=None), run=runner([]))


# ------------------------------------------------------------------ --reset-alignment

def test_the_reset_runs_first_through_the_single_writer(wa, capsys):
    calls = []
    out, _raw, code = check(wa, capsys, runner(calls), reset_alignment=True)
    assert code == 0 and kinds(calls) == ["reset", "queue", "queue"]
    assert calls[0] == [sys.executable, str(SCRIPTS / "loop-state-bump-counters.py"), "--reset-alignment"]
    assert out["reset_alignment"]["rc"] == 0 and out["reset_alignment"]["applied"] is True
    assert list(out)[:len(TODAY_KEYS)] == TODAY_KEYS and "program" not in out


@pytest.mark.parametrize("reset, rc", [
    ((0, "", "[loop-state-bump-counters] WARN: reset-alignment RMW failed (boom)"), 0),  # its fail-open exit
    ((0, "", ""), 0),                                                                     # no WM: silent exit 0
    ((3, "", "Traceback ..."), 3),
    (OSError("no python"), None),
])
def test_a_failed_reset_is_named_and_the_check_still_runs(wa, capsys, reset, rc):
    calls = []
    out, _raw, code = check(wa, capsys, runner(calls, reset=reset), reset_alignment=True)
    assert code == 0, "a failed reset never changes check's exit code"
    assert out["reset_alignment"]["rc"] == rc and out["reset_alignment"]["applied"] is False
    assert kinds(calls) == ["reset", "queue", "queue"]
    for key in TODAY_KEYS:
        assert key in out


def test_work_alignment_never_writes_the_counter_itself():
    src = SCRIPT.read_text(encoding="utf-8")
    assert "alignment_check_at" not in src and "working-memory" not in src


# ------------------------------------------------------------------ --program

def test_the_program_is_read_last_and_returned_whole(wa, capsys):
    calls = []
    out, _raw, code = check(wa, capsys, runner(calls), reset_alignment=True, program=True)
    assert code == 0 and kinds(calls) == ["reset", "queue", "queue", "program"]
    assert out["program"] == "# Program\nWhy this world exists.\n" and "program_error" not in out


@pytest.mark.parametrize("program, head", [
    ((1, "", "cat: /w/program.md: No such file or directory"), "1: cat: /w/program.md"),
    ((0, "  \n", ""), "0: world-cat.sh program.md printed nothing"),
    (OSError("no bash"), "None: could not run: no bash"),
])
def test_an_unread_program_is_program_error_never_empty_text(wa, capsys, program, head):
    out, _raw, code = check(wa, capsys, runner([], program=program), program=True)
    assert code == 0
    assert "program" not in out and out["program_error"].startswith(head)


# ------------------------------------------------------------------ the error paths keep both

def test_a_missing_self_still_resets_reads_the_program_and_exits_1(wa, capsys, monkeypatch, tmp_path):
    monkeypatch.setattr(wa, "SELF_PATH", tmp_path / "absent.md")
    calls = []
    out, _raw, code = check(wa, capsys, runner(calls), reset_alignment=True, program=True)
    assert code == 1 and out["error"] == "Self not found at <agent>/self.md"
    assert out["reset_alignment"]["applied"] is True and out["program"].startswith("# Program")
    assert kinds(calls) == ["reset", "program"]


def test_a_check_crash_under_the_flags_is_named_and_keeps_both(wa, capsys, monkeypatch):
    monkeypatch.setattr(wa, "check_result", lambda args, run: 1 / 0)
    out, _raw, code = check(wa, capsys, runner([]), reset_alignment=True, program=True)
    assert code == 1 and out["error"].startswith("check failed: ZeroDivisionError")
    assert out["reset_alignment"]["applied"] is True and "program" in out


def test_main_parses_both_flags(wa, monkeypatch):
    seen = {}
    monkeypatch.setattr(wa, "cmd_check", lambda args: seen.update(vars(args)))
    monkeypatch.setattr(sys, "argv", ["work-alignment.py", "check", "--reset-alignment", "--program"])
    wa.main()
    assert seen["reset_alignment"] is True and seen["program"] is True
    monkeypatch.setattr(sys, "argv", ["work-alignment.py", "check"])
    wa.main()
    assert seen["reset_alignment"] is False and seen["program"] is False


# ------------------------------------------------------------------ consumer pins

def test_select_makes_one_call_and_keeps_the_history_in_the_rationale():
    select = (REPO / ".claude/skills/aspirations-select/SKILL.md").read_text(encoding="utf-8")
    block = select[select.index("### Self-Alignment Check"):select.index("### No-Goals Path")]
    assert "Bash: work-alignment.sh check --reset-alignment --program {RM}" in block
    assert "reset_alignment.applied false" in block and "program_error" in block
    assert "Bash: py -3 core/scripts/loop-state-bump-counters.py" not in block
    assert "Bash: world-cat.sh program.md" not in block
    notes = (REPO / "core/config/rationale/aspirations-select-phase-notes.md").read_text(encoding="utf-8")
    sec = notes[notes.index("## Self-Alignment counter"):notes.index("## Cross-references")]
    assert "stayed frozen at 0 and only all_recurring / recurring_heavy ever triggered" in sec
    assert "loop-state-bump-counters.py is the single writer" in sec
