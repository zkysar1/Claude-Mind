#!/usr/bin/env python3
"""Boredom signal one-liner for aspirations-precheck Phase 0-pre.0b.

Reads the `loop_state` working-memory slot as JSON on stdin (the output of
`wm-read.sh loop_state --json`) and prints the routine-drift line the phase
used to have the model compute by hand, or nothing when there is no streak.
Pure observability: it writes nothing, and the auto-deep flip in Phase 4.1
fires whether or not this line is shown.

Keys, as the skill pinned them:
  signals.routine_streak_global   int, default 0. The on-disk sub-slot is
                                  `signals`, NOT the restored name
                                  `session_signals` (measured 2026-07-29).
  routine_streaks                 dict of goal id -> int, default {}.
  signals.routine_count_total     int, default 0.
  counted_goals_this_session      list, default []. NOT
                                  goals_completed_this_session, which is an int.

The global streak is capped in {0..4} (Block C flips at
routine_streak_global_ceiling=5 and resets), so global == 4 means the NEXT
routine close auto-deep-flips: that is the warning line.

Fail-open like the phase: null, empty or non-object input prints nothing and
exits 0. Input that is not JSON at all also prints nothing, but says so on
stderr, so a broken read is not mistaken for a clean streak.

Usage: bash core/scripts/wm-read.sh loop_state --json | bash core/scripts/boredom-surface.sh
       boredom-surface.sh --selftest
"""
import json
import sys


def _int(v, default=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def render(loop_state):
    """Return the one-line surface for a loop_state dict, or None to skip."""
    if not isinstance(loop_state, dict):
        return None
    signals = loop_state.get("signals")
    if not isinstance(signals, dict):
        signals = {}
    glob = _int(signals.get("routine_streak_global", 0))
    per_goal = loop_state.get("routine_streaks")
    if not isinstance(per_goal, dict):
        per_goal = {}
    per_goal = {str(k): _int(v) for k, v in per_goal.items()}
    total_rt = _int(signals.get("routine_count_total", 0))
    completed = loop_state.get("counted_goals_this_session")
    if not isinstance(completed, list):
        completed = []

    if glob == 0 and not any(v > 0 for v in per_goal.values()):
        return None

    top3 = sorted(((g, n) for g, n in per_goal.items() if n > 0),
                  key=lambda gn: gn[1], reverse=True)[:3]
    per_goal_s = ", ".join(f"{g}={n}" for g, n in top3) or "none"
    ratio_s = (f"{total_rt}/{len(completed)} routine" if completed
               else f"{total_rt} routine")
    if glob >= 4:
        return (f"▸ ⚠ BOREDOM: routine_streak_global={glob} (auto-deep at 5) | "
                f"per-goal: {per_goal_s} | session: {ratio_s} — pattern-matching "
                f"risk, deepen reasoning on next selection")
    return (f"▸ Boredom: routine_streak_global={glob} (auto-deep at 5) | "
            f"per-goal: {per_goal_s} | session: {ratio_s}")


def _selftest():
    assert render(None) is None
    assert render({}) is None
    assert render({"signals": {"routine_streak_global": 0},
                   "routine_streaks": {"g-1": 0}}) is None
    line = render({"signals": {"routine_streak_global": 2, "routine_count_total": 3},
                   "routine_streaks": {"g-1": 1, "g-2": 4, "g-3": 2, "g-4": 3},
                   "counted_goals_this_session": ["a", "b", "c", "d"]})
    assert line == ("▸ Boredom: routine_streak_global=2 (auto-deep at 5) | "
                    "per-goal: g-2=4, g-4=3, g-3=2 | session: 3/4 routine"), line
    warn = render({"signals": {"routine_streak_global": 4}})
    assert warn.startswith("▸ ⚠ BOREDOM: routine_streak_global=4"), warn
    assert "per-goal: none | session: 0 routine" in warn, warn
    # the restored name is not read (measured 2026-07-29)
    assert render({"session_signals": {"routine_streak_global": 4}}) is None
    print("boredom-surface selftest: ok")


def main(argv):
    if argv[1:] == ["--selftest"]:
        _selftest()
        return 0
    if argv[1:]:
        print("usage: wm-read.sh loop_state --json | boredom-surface.sh [--selftest]",
              file=sys.stderr)
        return 2
    raw = sys.stdin.read().strip()
    if not raw:
        return 0
    try:
        loop_state = json.loads(raw)
    except ValueError:
        print("boredom-surface: loop_state read was not JSON; nothing shown",
              file=sys.stderr)
        return 0
    line = render(loop_state)
    if line:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
