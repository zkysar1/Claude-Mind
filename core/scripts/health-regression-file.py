#!/usr/bin/env python3
"""health-regression-file.py: file the goals a health-regression verdict asks for.

Precheck Phase 0.5h runs `health-regression-check.sh --json` and gets a verdict.
Until this script the model then did the filing itself: two dedup queries on
origin_signal, composing a description from the verdict's fields, and two
hand-written goal JSON bodies piped to aspirations-add-goal.sh. All of that is
fixed text plus field substitution, so it lives here now.

Reads the verdict JSON on stdin (or --verdict-file) and, in order:

1. calibration_just_completed == true: query pending/in-progress/completed
   goals for origin_signal "idea:health-ledger-calibration-complete"; if none,
   file the one-time rollout goal in this agent's own maintenance aspiration
   (asp-001 as seeded; --source agent, the world queue also has an asp-001,
   g-115-2304).
2. tripped == true: query pending/in-progress goals for origin_signal
   "investigate:health-regression-<signal>"; if none, file the Investigate goal
   with a description composed from the verdict (window, composite, baseline,
   trend, consecutive count, top attribution candidates, the evolution-window
   note, calibration and revert eligibility, dedup key).

The dedup is an EXACT match on origin_signal, never a title substring: the
dedup keys live in origin_signal and the description, and a substring search
on prose titles would be vacuous (g-115-2196).

Phase 3 (tiered revert routing) stays in the digest: it posts a courtesy note
and files whatever health-revert.sh route hands back.

Prints one JSON object on stdout:
  {"calibration": "filed"|"exists"|"not-due"|"error",
   "investigate": "filed"|"exists"|"not-tripped"|"error",
   "goal_ids": {...}, "errors": [...]}
Exit 0 always (precheck must not stall); errors are reported in the JSON.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

CALIBRATION_SIGNAL = "idea:health-ledger-calibration-complete"
INVESTIGATE_PREFIX = "investigate:health-regression-"
TOP_CANDIDATES = 5
OPEN = "candidate,pending,in-progress,blocked"  # the Investigate parks at birth

CALIBRATION_DESCRIPTION = (
    "The health-ledger calibration AND-gate is now satisfied ({days} days / "
    "{records} records). Revert authority (Phase 3) is mathematically eligible. "
    "The rollout advances by editing health_regression.mode in "
    "core/config/aspirations.yaml; each step is reversible. (1) collect-only -> "
    "detect-and-report is LOW risk (adds Investigate reports, NEVER reverts) -- "
    "agent-judgable. (2) detect-and-report -> full GRANTS the agent authority to "
    "auto-revert its own Ring-3 framework changes (Ring 1.5/2 route to agent/user "
    "Unblocks, Ring 1 to the user) -- this is a deliberate, user-paced authority "
    "grant: leave at detect-and-report and let the user advance to full. Spec: "
    "core/config/conventions/health-ledger.md section 10. dedup:{dedup}"
)


def _run(script, *args, stdin=None):
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash"
    proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=180)
    return proc.returncode, proc.stdout, proc.stderr


def _exists(run, statuses, signal):
    """True when a goal with this origin_signal exists. Raises on an unreadable answer."""
    rc, out, err = run("aspirations-query.sh", "--goal-status", statuses,
                       "--goal-field", "origin_signal", signal)
    if rc != 0:
        raise RuntimeError("aspirations-query.sh exit %s: %s" % (rc, (err or "").strip()[:160]))
    try:
        rows = json.loads(out or "")
    except ValueError:
        raise RuntimeError("aspirations-query.sh: not JSON (%d bytes)" % len(out or ""))
    if not isinstance(rows, list):
        raise RuntimeError("aspirations-query.sh: expected a JSON array")
    return len(rows) > 0


def _home():
    """This agent's own maintenance aspiration:  as seeded, or the live one after it."""
    try:
        from _escalation_target import agent_home
        from _paths import AGENT_DIR
        return agent_home(AGENT_DIR)
    except Exception:  # noqa: BLE001  fallback: the id init-agent.sh seeds
        return "asp-001"


def _add(run, goal):
    rc, out, err = run("aspirations-add-goal.sh", _home(), "--source", "agent",
                       stdin=json.dumps(goal))
    if rc != 0:
        raise RuntimeError("aspirations-add-goal.sh exit %s: %s" % (rc, (err or out or "").strip()[:160]))
    try:
        rec = json.loads(out or "")
    except ValueError:
        return ""
    return str(rec.get("id") or rec.get("goal_id") or "") if isinstance(rec, dict) else ""


def calibration_goal(verdict):
    cal = verdict.get("calibration") or {}
    return {
        "title": "health-ledger calibration complete -- advance health_regression.mode when ready",
        "priority": "MEDIUM",
        "participants": ["agent", "user"],
        "category": "framework-architecture",
        "status": "pending",
        "origin_signal": CALIBRATION_SIGNAL,
        "description": CALIBRATION_DESCRIPTION.format(
            days=cal.get("days", "?"), records=cal.get("records", "?"),
            dedup=verdict.get("calibration_dedup_key", "")),
    }


def investigate_description(verdict):
    window = verdict.get("window") or [None, None]
    lines = [
        "Degraded signal: %s, window [%s -> %s]." % (verdict.get("signal"), window[0], window[-1]),
        "Composite %s vs baseline %s, trend %s, %s consecutive iterations below baseline."
        % (verdict.get("composite"), verdict.get("baseline"),
           verdict.get("composite_trend"), verdict.get("consecutive")),
    ]
    cands = verdict.get("candidates") or []
    if cands:
        lines.append("Top attribution candidates:")
        for c in cands[:TOP_CANDIDATES]:
            lines.append("  %s ring=%s %s %s (%s)" % (c.get("score"), c.get("ring"),
                         c.get("authority"), c.get("path"), c.get("commit")))
    else:
        lines.append("Top attribution candidates: none found in the window.")
    if verdict.get("evolution_change_in_window"):
        lines.append("NOTE: a meta-strategy change occurred in this window; the dip may be "
                     "an intended evolution experiment, not a bug.")
    lines.append("Calibrated: %s; revert_eligible: %s."
                 % (verdict.get("calibrated"), verdict.get("revert_eligible")))
    lines.append("dedup:%s" % verdict.get("dedup_key", ""))
    return "\n".join(lines)


def investigate_goal(verdict):
    signal = verdict.get("signal")
    return {
        "title": "Investigate: health regression on %s" % signal,
        "priority": "MEDIUM",
        "participants": ["agent"],
        "category": "framework-architecture",
        "origin_signal": INVESTIGATE_PREFIX + str(signal),
        "description": investigate_description(verdict),
    }


def file_goals(verdict, run=_run):
    result = {"calibration": "not-due", "investigate": "not-tripped",
              "goal_ids": {}, "errors": []}
    if verdict.get("calibration_just_completed") is True:
        try:
            if _exists(run, OPEN + ",completed", CALIBRATION_SIGNAL):
                result["calibration"] = "exists"
            else:
                result["goal_ids"]["calibration"] = _add(run, calibration_goal(verdict))
                result["calibration"] = "filed"
        except RuntimeError as e:
            result["calibration"] = "error"
            result["errors"].append(str(e))
    if verdict.get("tripped") is True:
        signal = verdict.get("signal")
        try:
            if not signal:
                raise RuntimeError("tripped verdict carries no signal")
            if _exists(run, OPEN, INVESTIGATE_PREFIX + str(signal)):
                result["investigate"] = "exists"
            else:
                result["goal_ids"]["investigate"] = _add(run, investigate_goal(verdict))
                result["investigate"] = "filed"
        except RuntimeError as e:
            result["investigate"] = "error"
            result["errors"].append(str(e))
    return result


def main(argv=None, run=_run, stdin=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--verdict-file", default=None,
                    help="read the verdict JSON from this file instead of stdin")
    args = ap.parse_args(argv)
    try:
        text = (Path(args.verdict_file).read_text(encoding="utf-8") if args.verdict_file
                else (stdin if stdin is not None else sys.stdin.read()))
        verdict = json.loads(text)
        if not isinstance(verdict, dict):
            raise ValueError("verdict is not a JSON object")
    except (OSError, ValueError) as e:
        print(json.dumps({"calibration": "error", "investigate": "error",
                          "goal_ids": {}, "errors": ["unreadable verdict: %s" % e]}))
        return 0
    print(json.dumps(file_goals(verdict, run)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
