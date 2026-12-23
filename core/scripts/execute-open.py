#!/usr/bin/env python3
"""The fixed calls that open every goal's execution (aspirations-execute 4-pre, 3.9 and 4).

Each step is advisory and fail-open, and each keeps its own output:

  1. target-state-probe.sh --goal-id G --output json. Greps the files the goal names for
     the identifiers it would add (rb-382, g-115-141). already_present → the model journals
     "target-state-probe: <summary>"; Phase 5 verification is still the ground truth, never
     an auto-skip. A crash or no extraction gives verdict unknown.
  2. pre-execution convention: load-conventions.sh pre-execution, plus a real existence test
     of $WORLD_DIR/conventions/pre-execution.md (a bare `test -f` prints nothing either way,
     which is zero signals). The convention is procedural, so its path is reported whenever
     the file exists, not only on first load. Its steps are the model's; a SKIP → Phase 7.
  3. iteration-push.sh --no-push: fetch and integrate origin, stopping before the push
     decision (g-115-3262: a tree frozen since the last close read a median of 7 commits
     behind origin). Throttled by FETCH_HEAD age, so it is usually silent. A dirty tree or a
     conflict aborts cleanly and logs; it never overwrites.
  4. unblock-intake-probe.sh --goal-id G --source S (g-115-1017, rb-1111): for an aged
     Unblock goal, whether an independent commit already fixed the cited bug. Rendered as
     the one line the skill printed; skipped (not an Unblock, too fresh, disabled) is silent.
     probable-fix-landed → verify-and-close is the expected path, not a redundant fix.
  5. forged-skill-surface.py with NO goal argument: the whole forged registry, every goal
     (g-115-3811, sig-48). Unconditional by design: no matcher scored above 0.12 precision
     (g-115-4446), and a skip condition is one more thing that can be wrong. Scan it; if a
     listed skill already does this goal's procedure, invoke it instead of hand-rolling.

Status in-progress and `started` ride the claim's --start (g-374-495); this writes neither.
A cross-agent goal's ${ENV_PREFIX} goes on this one call; every step inherits it.

Prints each step's output, then one JSON summary line. Exit 0 always (2 on bad arguments).
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

FORGED_ARGS: tuple = ()   # the whole registry: never a per-goal argument


def _run(script: str, *args: str) -> subprocess.CompletedProcess:
    from _runtime_bash import bash_cmd  # guard-580/581: never a bare "bash"
    cmd = [sys.executable, str(SCRIPT_DIR / script), *args] if script.endswith(".py") \
        else bash_cmd(SCRIPT_DIR / script, *args)
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=300)


def _call(run, script, *args):
    try:
        proc = run(script, *args)
        return proc.returncode, proc.stdout or "", (proc.stderr or "").strip()
    except Exception as exc:  # noqa: BLE001 - every step is fail-open
        return None, "", str(exc)[:300]


def _json(text):
    try:
        val = json.loads(text)
        return val if isinstance(val, dict) else None
    except ValueError:
        return None


def unblock_line(res: dict) -> str | None:
    status = res.get("status")
    sig = (res.get("signals") or [])[:2]
    if status == "probable-fix-landed":
        return (f"▸ UNBLOCK INTAKE PROBE: probable-fix-landed ({res.get('recommendation')}; "
                f"signals: {sig})")
    if status == "bug-still-present":
        return f"▸ UNBLOCK INTAKE PROBE: bug-still-present ({sig})"
    if status == "inconclusive":
        return (f"▸ UNBLOCK INTAKE PROBE: inconclusive ({res.get('skip_reason') or 'no signal'}); "
                "proceed normally")
    return None


def open_goal(goal_id: str, source: str, world_dir, run=None) -> tuple[dict, list[str]]:
    run = run or _run
    say: list[str] = []
    out: dict = {"goal_id": goal_id, "errors": {}}

    rc, so, se = _call(run, "target-state-probe.sh", "--goal-id", goal_id, "--output", "json")
    probe = _json(so)
    if probe is None:
        out["target_state"] = {"verdict": "unknown"}
        out["errors"]["target_state"] = se or f"rc={rc}, unparseable output"
    else:
        verdict = (probe.get("probe") or {}).get("verdict") or probe.get("verdict") or "unknown"
        out["target_state"] = {"verdict": verdict, "summary": probe.get("summary")}
        if verdict == "already_present":
            say.append(f"▸ TARGET-STATE PROBE: already_present: {probe.get('summary')}")

    rc, so, se = _call(run, "load-conventions.sh", "pre-execution")
    if so.strip():
        say.append(so.strip())
    conv = Path(world_dir) / "conventions" / "pre-execution.md" if world_dir else None
    present = bool(conv and conv.is_file())
    out["pre_execution"] = {"convention": "present" if present else "absent"}
    if present:
        out["pre_execution"]["path"] = str(conv)
        say.append(f"▸ PRE-EXECUTION: follow {conv} (a step returning SKIP → Phase 7)")
    if rc not in (0, None) or (rc is None and se):
        out["errors"]["pre_execution"] = se or f"rc={rc}"

    rc, so, se = _call(run, "iteration-push.sh", "--no-push")
    if so.strip():
        say.append(so.strip())
    out["integrate"] = {"rc": rc}
    if rc != 0:
        out["errors"]["integrate"] = se[-300:] or f"rc={rc}"

    rc, so, se = _call(run, "unblock-intake-probe.sh", "--goal-id", goal_id, "--source", source)
    ub = _json(so)
    if ub is None:
        out["unblock_intake"] = {"status": "unread"}
        out["errors"]["unblock_intake"] = se or f"rc={rc}, unparseable output"
    else:
        out["unblock_intake"] = {k: ub.get(k) for k in ("status", "recommendation", "signals")}
        line = unblock_line(ub)
        if line:
            say.append(line)

    rc, so, se = _call(run, "forged-skill-surface.py", *FORGED_ARGS)
    if so.strip():
        say.append(so.rstrip())
    out["forged_skills"] = {"printed": bool(so.strip())}
    if rc != 0:
        out["errors"]["forged_skills"] = se or f"rc={rc}"
    return out, say


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--goal", required=True)
    ap.add_argument("--source", required=True, choices=["world", "agent"])
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    from _paths import WORLD_DIR
    out, say = open_goal(args.goal, args.source, WORLD_DIR)
    for block in say:
        print(block)
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
