#!/usr/bin/env python3
"""The idle path's bookkeeping before its background sleep, in one call.

Both idle sleeps end an iteration the same way: aspirations-all-blocked B7.2 (the
quiescence branch from B6.5/B6.8 and the B7 backoff branch both funnel through it) and
the loop digest's dry-idle terminal (an empty queue after generation, g-115-2084-c).
Before the sleep:

  1. commit: iteration-commit.sh --goal-id <label> --title "Maintain: encode learning
     produced on the idle path" --outcome deep --repo $PROJECT_ROOT. iteration-commit
     runs inside iteration-close only when a goal closes, and the idle path closes none,
     yet it writes guardrails, reasoning-bank entries, tree nodes, new goals and board
     posts (measured 2026-08-08 on a production box: 16 dirty files, 0 unpushed
     commits). This is the idle path's only commit point; the dry terminal had none.
     The label is a deliberate synthetic id: a clean `chore(<label>): ...` subject that
     cannot collide with sq-018's per-goal ledger grep. --outcome deep is required
     (routine skips outright). Why it commits on most idle cycles:
     core/config/rationale/idle-path-commit-cost.md. Any rc is reported and the sleep
     goes ahead: a failed commit must not strand the loop awake.
  2. wake stamp (--set-wake, the dry path; B7 writes its own): blocked_sleep_until =
     now + seconds through wm-set.sh. Phase -0.5e alone expires and clears it.
  3. diary row: "B7.2: yielding via bg interruptible-sleep <n>s (<mode>)" (g-357-88).
     A narrated yield leaves no row, and dry-spin-guard.py reads its absence.
  4. prints the exact terminal command: interruptible-sleep.sh (its 1 s stop check lets
     /stop land in seconds), prefixed QUIESCENCE_SLEEP=1 (quiescence: informational
     wakes demoted) or DRY_SLEEP=1 (dry: registered, not demoted), bare for backoff.

The terminal itself stays the model's: it runs the printed command as a background
Bash call (run_in_background=true) and RETURNs. The registered background job IS the
terminal (guard-153, guard-967); the harness re-invokes on its exit. Choosing the
seconds and the mode stays upstream (B6.5, B7, dry-idle-tick.py).

Prints JSON; exit 0 whatever the commit, stamp or diary did (each is reported), 2 on
bad arguments.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

TITLE = "Maintain: encode learning produced on the idle path"
PREFIX = {"quiescence": "QUIESCENCE_SLEEP=1 ", "dry": "DRY_SLEEP=1 ", "backoff": ""}


def _run(script: str, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
    from _runtime_bash import bash_cmd  # guard-580/581: never a bare "bash"
    return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=300)


def _step(run, script, *args, stdin=None) -> dict:
    try:
        proc = run(script, *args, stdin=stdin)
    except Exception as exc:  # noqa: BLE001 - reported; the sleep goes ahead
        return {"rc": None, "error": str(exc)[:300]}
    res = {"rc": proc.returncode}
    tail = (proc.stdout + proc.stderr).strip().splitlines()[-2:]
    if tail:
        res["tail"] = tail
    return res


def yield_idle(seconds: int, mode: str, label: str, set_wake: bool, repo: str,
               run=None, now=None) -> dict:
    run = run or _run
    now = now or datetime.now()
    out: dict = {"commit": _step(run, "iteration-commit.sh", "--goal-id", label, "--title", TITLE,
                                 "--outcome", "deep", "--repo", repo)}
    if set_wake:
        wake_at = (now + timedelta(seconds=seconds)).isoformat(timespec="seconds")
        out["wake_at"] = wake_at
        out["wake_stamp"] = _step(run, "wm-set.sh", "blocked_sleep_until",
                                  stdin=json.dumps(wake_at))
    row = {"entry_type": "finding",
           "content": f"B7.2: yielding via bg interruptible-sleep {seconds}s ({mode})"}
    out["diary"] = _step(run, "execution-diary.sh", "append", stdin=json.dumps(row))
    out["sleep_cmd"] = f"{PREFIX[mode]}bash core/scripts/interruptible-sleep.sh {seconds}"
    out["then"] = "run sleep_cmd with run_in_background=true, then RETURN; no prose after it"
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--seconds", required=True, type=int)
    ap.add_argument("--mode", required=True, choices=sorted(PREFIX))
    ap.add_argument("--label", default="all-blocked", choices=["all-blocked", "dry-idle"])
    ap.add_argument("--set-wake", action="store_true",
                    help="write blocked_sleep_until = now + seconds (the dry path)")
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return 2 if exc.code else 0
    if args.seconds <= 0:
        print("idle-yield: --seconds must be positive", file=sys.stderr)
        return 2
    from _paths import PROJECT_ROOT
    print(json.dumps(yield_idle(args.seconds, args.mode, args.label, args.set_wake,
                                str(PROJECT_ROOT)), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
