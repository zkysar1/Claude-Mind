#!/usr/bin/env python3
"""entry-idle-chain -- aspirations/SKILL.md Phases -0.5e.0 .. -0.5e' in one call.

The orchestrator used to make five Bash calls in a fixed order on every loop
iteration and read each one's stdout for a banner, stopping at the first:

  -0.5e.0   quiescence-cycle-cache.py check  "=== QUIESCENCE CACHE HIT ==="
  -0.5e.0b  dry-idle-cycle-cache.py check    "=== DRY-IDLE CACHE HIT ==="
  -0.5e.0c  dry-spin-guard.py check          "=== DRY-SPIN GUARD ==="
  -0.5e     idle-tick.sh                     "=== IDLE TICK ==="
  -0.5e'    quiescence-gate.py verify-wake   rc 0 clean, rc 2 drift

On a working loop all five miss. This script runs the same five scripts,
unchanged, in that order, and stops at the first that issues a directive. Every
child's stdout is passed through verbatim (a directive is the exact text the
script printed); its stderr goes straight to ours. The last stdout line is the
outcome, and the exit code says the same:

  entry-idle: HIT <quiescence|dry-idle|dry-spin>   exit 10  later steps not run
  entry-idle: IDLE-TICK                            exit 11  verify-wake not run
  entry-idle: HELD verify-wake                     exit 12  --hold-verify-wake
  entry-idle: CLEAN verify-wake rc=0               exit 0
  entry-idle: DRIFT verify-wake rc=2               exit 20  file an Investigate goal
  entry-idle: VERIFY-WAKE-ERROR rc=<n>             exit 21  advisory step failed

Each step keeps its own exit handling, so a failure is never reported as a
clean "no directive":
  - A banner on stdout is the directive whatever the rc (the SKILL read stdout).
  - A check or idle-tick that exits non-zero with no banner falls through, as
    each one's fail-open contract says (and as the SKILL did), but it is named
    on stderr and on the outcome line as `failed=<step>:rc=<n>`.
  - verify-wake's rc is carried, never collapsed: 2 with its "miss" JSON is
    DRIFT; any other non-zero rc is VERIFY-WAKE-ERROR, not CLEAN (python's
    can't-open-file and argparse also exit 2).
  - No outcome line (a crash of this script, a usage error) means the chain did
    not finish: the caller runs the calls by hand, in the entry-battery footer's
    order.

--hold-verify-wake: Phase -0.5e Branch B (blocked_sleep_until set, idle-tick
silent) runs BEFORE verify-wake and can RETURN into a re-sleep, in which case
verify-wake must not run that turn (it consumes the quiescence snapshot and
records the sleep length). The caller passes this flag when the entry battery's
blocked_sleep_until payload is set or unknown; the chain then stops after
idle-tick, and the caller runs Branch B and then verify-wake itself.

Children get no stdin (idle-tick parses a hook's stdin when no agent is bound,
so an inherited stdin could block). --scripts-dir is for tests only.

Invocation: MIND_AGENT=<agent> bash core/scripts/entry-idle-chain.sh [--hold-verify-wake]
LLM-reduction inventory item 364.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

# (name, script, args, banner) in protocol order. A ".py" script runs under this
# interpreter, a ".sh" under the resolved bash.
STEPS = (
    ("quiescence", "quiescence-cycle-cache.py", ("check",), "=== QUIESCENCE CACHE HIT ==="),
    ("dry-idle", "dry-idle-cycle-cache.py", ("check",), "=== DRY-IDLE CACHE HIT ==="),
    ("dry-spin", "dry-spin-guard.py", ("check",), "=== DRY-SPIN GUARD ==="),
    ("idle-tick", "idle-tick.sh", (), "=== IDLE TICK ==="),
)
VERIFY_WAKE = ("verify-wake", "quiescence-gate.py", ("verify-wake",))

EXIT_CLEAN, EXIT_HIT, EXIT_IDLE_TICK, EXIT_HELD = 0, 10, 11, 12
EXIT_DRIFT, EXIT_VERIFY_ERROR = 20, 21


def _argv(scripts_dir: Path, script: str, args: tuple) -> list:
    path = scripts_dir / script
    if script.endswith(".sh"):
        from _runtime_bash import BASH

        return [BASH, path.as_posix(), *args]
    return [sys.executable, str(path), *args]


def _run(scripts_dir: Path, script: str, args: tuple) -> tuple:
    """(rc, stdout). A spawn failure is rc 127 with empty stdout."""
    try:
        proc = subprocess.run(_argv(scripts_dir, script, args), stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, text=True, encoding="utf-8",
                              errors="replace")
    except OSError as exc:
        print(f"entry-idle: could not start {script}: {exc}", file=sys.stderr)
        return 127, ""
    return proc.returncode, proc.stdout or ""


def _pass_through(out: str) -> None:
    if out:
        sys.stdout.write(out if out.endswith("\n") else out + "\n")


def _is_miss(out: str) -> bool:
    """verify-wake's drift report: rc 2 alone also comes from python's
    can't-open-file and from argparse, so the JSON must say "miss"."""
    lines = [ln for ln in out.splitlines() if ln.strip()]
    try:
        return json.loads(lines[-1]).get("outcome") == "miss"
    except (IndexError, ValueError, AttributeError):
        return False


def _outcome(text: str, failed: list) -> None:
    note = f" failed={','.join(failed)}" if failed else ""
    print(f"entry-idle: {text}{note}", flush=True)


def run(scripts_dir: Path, hold_verify_wake: bool) -> int:
    failed: list = []
    for name, script, args, banner in STEPS:
        rc, out = _run(scripts_dir, script, args)
        _pass_through(out)
        if rc != 0:
            failed.append(f"{name}:rc={rc}")
        if banner in out:
            if name == "idle-tick":
                _outcome("IDLE-TICK", failed)
                return EXIT_IDLE_TICK
            _outcome(f"HIT {name}", failed)
            return EXIT_HIT
        if rc != 0:
            print(f"entry-idle: {name} exited rc={rc} with no directive; passed as a MISS "
                  "(its fail-open contract)", file=sys.stderr)
    if hold_verify_wake:
        _outcome("HELD verify-wake", failed)
        return EXIT_HELD
    name, script, args = VERIFY_WAKE
    rc, out = _run(scripts_dir, script, args)
    _pass_through(out)
    if rc == 0:
        _outcome("CLEAN verify-wake rc=0", failed)
        return EXIT_CLEAN
    if rc == 2 and _is_miss(out):
        _outcome("DRIFT verify-wake rc=2", failed)
        return EXIT_DRIFT
    _outcome(f"VERIFY-WAKE-ERROR rc={rc}", failed)
    return EXIT_VERIFY_ERROR


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--hold-verify-wake", action="store_true",
                        help="stop after idle-tick (Phase -0.5e Branch B is due or unknown)")
    parser.add_argument("--scripts-dir", default=None, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    scripts_dir = Path(args.scripts_dir) if args.scripts_dir else SCRIPT_DIR
    return run(scripts_dir, args.hold_verify_wake)


if __name__ == "__main__":
    sys.exit(main())
