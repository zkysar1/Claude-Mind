#!/usr/bin/env python3
"""The orchestrator's loop-state restore (aspirations SKILL Phase -0.5), in one call.

LOOP_CONTINUE re-invokes the orchestrator every iteration, so its session counters live in
the WM `loop_state` slot. This reads that slot and prints the counters under the names the
orchestrator binds:

  goals_completed_this_session      <- loop_state.goals_completed
  productive_goals_this_session     <- loop_state.productive_goals
  evolutions_this_session           <- loop_state.evolutions
  last_evolution_goal_count         <- loop_state.last_evolution_at
  goals_since_last_alignment_check  <- loop_state.alignment_check_at
  aspirations_touched_this_session  <- loop_state.touched
  session_signals                   <- loop_state.signals

When the slot is null or not an object, this is the session's first iteration: the counters
come from core/scripts/_loop_state_defaults.py (the single source of the default shape, which
the orchestrator used to copy by hand), and session_count goes up by one through
aspirations-meta-update.sh --source world, from the value aspirations-read.sh --meta reports.
Only the first iteration counts. It never writes loop_state: the loop's own writers do.

Every path prints session_count, the orchestrator's one source for it (its session-end
consolidation passes it on). A continuing iteration, or an unreadable slot, reads
aspirations-read.sh --source world --meta and prints the value without bumping it. When that
read fails or carries no integer, session_count is null and session_count_error says why and
what to run instead: never a guessed 0.

Prints one JSON object. Exit 0; 1 when the slot could not be read (nothing written; the
counters printed are the defaults and session_count was NOT bumped).

--entry-marks (the orchestrator's Phase -0.5 call) first runs the two marks the skill used to
run as their own Bash calls, in the same order and with the same arguments:
`session-signal-set.sh loop-active`, then `heartbeat-tick.sh` (no arguments, so its IDLE-state
gate still applies). Each mark's stdout and stderr go to this script's stderr uncaptured
(rb-400: heartbeat-tick.sh is never silenced), so stdout stays the one JSON object. Neither
mark's exit code was ever read, so neither can block the restore: a mark that fails, is
refused (heartbeat-tick.sh exits 2) or cannot start gets one line of its own on stderr, and
the restore then runs, prints and exits exactly as it does without the flag. Any other
argument exits 2 and runs nothing.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

MAPPING = (("goals_completed_this_session", "goals_completed"),
           ("productive_goals_this_session", "productive_goals"),
           ("evolutions_this_session", "evolutions"),
           ("last_evolution_goal_count", "last_evolution_at"),
           ("goals_since_last_alignment_check", "alignment_check_at"),
           ("aspirations_touched_this_session", "touched"),
           ("session_signals", "signals"))
SESSION_COUNT_FALLBACK = ("; session_count unknown, not 0: when the session ends, read it with "
                          "aspirations-read.sh --meta and pass that")


def _run(script: str, *args: str) -> subprocess.CompletedProcess:
    from _runtime_bash import bash_cmd  # guard-580/581: never a bare "bash"
    return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=120)


def _json(text):
    try:
        return json.loads(text) if text and text.strip() else None
    except ValueError:
        return None


def counters(state: dict) -> dict:
    from _loop_state_defaults import defaults
    base = defaults()
    return {name: state.get(key, base[key]) for name, key in MAPPING}


def _session_count(meta) -> int | None:
    for obj in (meta, (meta or {}).get("meta") if isinstance(meta, dict) else None):
        n = obj.get("session_count") if isinstance(obj, dict) else None
        if isinstance(n, int) and not isinstance(n, bool):
            return n
    return None


def _read_session_count(run) -> tuple[int | None, str | None]:
    """(session_count, None) from the world meta, or (None, why) when it cannot be read."""
    try:
        proc = run("aspirations-read.sh", "--source", "world", "--meta")
    except Exception as exc:  # noqa: BLE001
        return None, f"aspirations-read.sh --meta failed: {str(exc)[:200]}"
    if proc.returncode != 0:
        return None, (f"aspirations-read.sh --meta exited {proc.returncode}: "
                      f"{(proc.stderr or '').strip()[:200]}")
    n = _session_count(_json(proc.stdout))
    if n is None:
        return None, "aspirations-read.sh --meta carried no integer session_count"
    return n, None


def _with_count(out: dict, run) -> dict:
    n, err = _read_session_count(run)
    out["session_count"] = n
    if err:
        out["session_count_error"] = err + SESSION_COUNT_FALLBACK
    return out


def restore(run=None) -> tuple[dict, int]:
    run = run or _run
    from _loop_state_defaults import defaults
    try:
        proc = run("wm-read.sh", "loop_state", "--json")
    except Exception as exc:  # noqa: BLE001
        proc = None
        err = str(exc)[:200]
    if proc is None or proc.returncode != 0:
        out = {"first_iteration": None, "read_error": err if proc is None else
               f"wm-read.sh rc={proc.returncode}: {(proc.stderr or '').strip()[:200]}",
               "session_count_bumped": False, **counters(defaults())}
        return _with_count(out, run), 1
    state = _json(proc.stdout)
    if isinstance(state, dict):
        return _with_count({"first_iteration": False, **counters(state)}, run), 0
    out = _with_count({"first_iteration": True, "session_count_bumped": False,
                       **counters(defaults())}, run)
    n = out["session_count"]
    if n is None:
        out["bump_error"] = ("aspirations-read.sh --meta gave no session_count: bump it by hand "
                             "with aspirations-meta-update.sh --source world session_count <N+1>")
        return out, 0
    try:
        bump = run("aspirations-meta-update.sh", "--source", "world", "session_count", str(n + 1))
        ok = bump.returncode == 0
        err = (bump.stderr or "").strip()[:200]
    except Exception as exc:  # noqa: BLE001
        ok, err = False, str(exc)[:200]
    out["session_count"] = n + 1 if ok else n
    out["session_count_bumped"] = ok
    if not ok:
        out["bump_error"] = f"aspirations-meta-update.sh failed: {err}"
    return out, 0


ENTRY_MARKS = (("session-signal-set.sh", "loop-active"), ("heartbeat-tick.sh",))


def _run_mark(script: str, *args: str) -> int:
    """One entry mark, its stdout and stderr on this script's stderr (fd 2), uncaptured."""
    from _runtime_bash import bash_cmd  # guard-580/581: never a bare "bash"
    return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), stdout=2,
                          timeout=120).returncode


def entry_marks(run_mark=None) -> list[str]:
    """Run both marks in order; return one line per mark that did not exit 0. Never raises."""
    run_mark = run_mark or _run_mark
    lines = []
    for script, *args in ENTRY_MARKS:
        name = " ".join((script, *args))
        sys.stderr.flush()
        try:
            rc = run_mark(script, *args)
            why = None if rc == 0 else (f"refused rc={rc}" if rc == 2 and script ==
                                        "heartbeat-tick.sh" else f"failed rc={rc}")
        except Exception as exc:  # noqa: BLE001
            why = f"failed: {str(exc)[:200]}"
        if why:
            line = f"loop-state-restore: entry mark {name} {why}; the restore runs as usual"
            print(line, file=sys.stderr, flush=True)
            lines.append(line)
    return lines


def main(argv=None) -> int:
    marks = argv == ["--entry-marks"]
    if argv and not marks:
        print("loop-state-restore: the only argument it takes is --entry-marks", file=sys.stderr)
        return 2
    if marks:
        entry_marks()
    out, rc = restore()
    print(json.dumps(out))
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
