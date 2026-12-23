"""Controls for core/scripts/boredom-surface.sh (aspirations-precheck Phase 0-pre.0b).

The phase used to have the model compute its one-line routine-drift surface by
hand from the `loop_state` slot. The script now computes it, so the keys the
skill pinned (and the measured traps behind two of them) are pinned here.
Input is JSON on stdin; no Mind store is read or written.
"""
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _bash_helpers import BASH  # noqa: E402  (needs the path insert above)

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "core" / "scripts" / "boredom-surface.sh"
SKILL = REPO_ROOT / ".claude" / "skills" / "aspirations-precheck" / "SKILL.md"


def _run(stdin):
    r = subprocess.run([BASH, str(SCRIPT)], input=stdin, capture_output=True,
                       text=True, timeout=30, cwd=REPO_ROOT)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip(), r.stderr


def test_null_and_empty_print_nothing():
    for stdin in ("null", "", "{}", "[]"):
        assert _run(stdin)[0] == "", stdin


def test_clean_streak_prints_nothing():
    state = {"signals": {"routine_streak_global": 0}, "routine_streaks": {"g-1": 0}}
    assert _run(json.dumps(state))[0] == ""


def test_informational_line_top_three_and_ratio():
    state = {"signals": {"routine_streak_global": 2, "routine_count_total": 3},
             "routine_streaks": {"g-1": 1, "g-2": 4, "g-3": 2, "g-4": 3},
             "counted_goals_this_session": ["a", "b", "c", "d"]}
    out, _ = _run(json.dumps(state))
    assert out == ("▸ Boredom: routine_streak_global=2 (auto-deep at 5) | "
                   "per-goal: g-2=4, g-4=3, g-3=2 | session: 3/4 routine")


def test_per_goal_streak_alone_still_surfaces():
    out, _ = _run(json.dumps({"routine_streaks": {"g-7": 1}}))
    assert out.startswith("▸ Boredom: routine_streak_global=0"), out
    assert "per-goal: g-7=1 | session: 0 routine" in out


def test_near_threshold_warning_at_four():
    out, _ = _run(json.dumps({"signals": {"routine_streak_global": 4}}))
    assert out.startswith("▸ ⚠ BOREDOM: routine_streak_global=4 (auto-deep at 5)"), out
    assert out.endswith("pattern-matching risk, deepen reasoning on next selection")


def test_reads_signals_not_the_restored_name():
    # measured 2026-07-29: reading `session_signals` returned 0 while the slot held 43
    out, _ = _run(json.dumps({"session_signals": {"routine_streak_global": 4}}))
    assert out == ""


def test_ratio_counts_the_list_not_the_int_counter():
    # goals_completed_this_session is an int counter; the list is counted_goals_this_session
    state = {"signals": {"routine_streak_global": 1, "routine_count_total": 2},
             "goals_completed_this_session": 9,
             "counted_goals_this_session": ["a", "b", "c"]}
    out, _ = _run(json.dumps(state))
    assert out.endswith("session: 2/3 routine"), out


def test_unparseable_input_is_quiet_on_stdout_but_named_on_stderr():
    out, err = _run("not json")
    assert out == ""
    assert "not JSON" in err


def test_skill_calls_the_script_instead_of_computing_the_line():
    text = SKILL.read_text(encoding="utf-8")
    start = text.index("## Phase 0-pre.0b:")
    body = text[start:text.index("## Phase 0-pre.0c:")]
    assert "wm-read.sh loop_state --json | bash core/scripts/boredom-surface.sh" in body
    assert "top3" not in body and "per_goal_s" not in body


def test_phase_0_5b_why_text_points_at_its_rationale_sections():
    text = SKILL.read_text(encoding="utf-8")
    notes = (REPO_ROOT / "core" / "config" / "rationale"
             / "aspirations-precheck-phase-notes.md").read_text(encoding="utf-8")
    for section, pinned in (
            ("0.5b pre-probe retrieval", "canonical-probe lesson encoded in rb-246"),
            ("0.5b.1 legacy blocker shape", "Do NOT \"fix\" this by flipping the reads"),
            ("0.5b.1 re-send cooldown", "Before g-115-2400 blocker_age_hours served both roles")):
        assert f"§ {section}" in text, section
        assert f"## {section}\n" in notes, section
        assert pinned in notes, pinned
    # the imperatives the moved comments guarded (read both legacy names, re-send on
    # re_escalation_hours) run in blocker-escalation-due.py, which the skill calls;
    # test_blocker_escalation_due.py pins both behaviours
    assert "Bash: bash core/scripts/blocker-escalation-due.sh --json" in text
    assert "Bash: bash core/scripts/blocker-escalation-due.sh --record" in text
