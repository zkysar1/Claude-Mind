#!/usr/bin/env python3
"""Decide Phase 3.95's depth estimate in code instead of in prose.

Phase 3.95 of `aspirations-execute` pre-commits a goal to a depth tier before
it runs, so `reflect-on-outcome` Step 0.75 can log the mismatch afterward and
Phase 3.96 can gate its failure prediction on "deep". The tier rule was prose
the model evaluated by hand at every claim. Measured in the agents' changelogs
(2026-05 to 2026-12): 136 `estimated_depth` writes against 3,998
`outcome_class` writes, so the step ran on about one goal in thirty, and
Step 0.75 skips every goal that has no estimate. A script writes it every time.

Two modes. Same goal, same estimate, on every box.

  stdin: the caller passes the goal object (JSON) and gets the estimate JSON.
  --goal <id> --source <world|agent> --apply: the Phase 3.95 call. Reads the
    goal through `aspirations-query.sh --goal-field id <id> --full` (the store
    is daemon-only), keeps the live row whose `source` matches (the query reads
    both queues and has no --source), writes estimated_depth and
    estimated_seconds with `aspirations-update-goal.sh --source`, reads them
    back, and prints one line (on a deep tier, a Gate 2 line too; see below):
      depth: deep 2100s (research, design or investigate) written
    Before this mode the model typed the whole goal record back as a shell
    argument and copied the result into two writes; in the 2026-12 changelogs
    13 estimated_depth writes stood against 224 status writes.
    Run it with the caller's ${ENV_PREFIX}: the reads and writes inherit
    MIND_AGENT, so a cross-agent goal is read from and written to its owner.

Fields used: recurring, outcome_class (the last close's class), title,
category, verification.checks.

Output (JSON on stdout):
  estimated_depth    "routine" | "standard" | "deep"
  estimated_seconds  the tier's midpoint (routine 75, standard 360, deep 2100)
  basis              which rule decided it

The rule, in order:
  1. recurring with a last `outcome_class` -> that class (routine_spark counts
     as routine). The last close is the best evidence of the next one.
  2. a research, design or investigate goal, or more than two verification
     checks -> deep.
  3. recurring -> routine (no history, at most two checks, not research).
  4. otherwise -> standard.

Two parts of the old prose are not decided here, because nothing produces
their input: "category in the last-50 histogram" (no script keeps that
histogram) and "narrow the seconds if pattern-signature evidence exists".
The model was guessing both; the estimate now says only what it can back.

Usage:
  printf '%s' "$GOAL_JSON" | bash core/scripts/depth-estimate.sh
  bash core/scripts/depth-estimate.sh --goal <id> --source <world|agent> --apply
Exit 2: the stdin input was not a JSON object, or bad arguments.
Exit 3 (--goal): no live row, more than one, or a reply that is not a JSON list:
  "depth: goal unreadable (<reason>) - no estimate", and never a tier.
Exit 4 (--goal): the estimate line plus "NOT WRITTEN (<reason>)" when a write
  fails or the read-back disagrees, so Phase 3.96 still has the tier.

On a deep tier (exit 0 or 4) --apply prints a second line, Phase 3.96's Gate 2
verdict, so the model stops opening the 240 KB config for one flag:
  Gate 2: off (core/config/aspirations.yaml anticipatory_reflection.enabled: false;
    GATE_3_96_ENABLED unset)    <- one line when printed
It reads the flag the skill names, in core/config/aspirations.yaml itself (no
meta overlay: the skill never read one), with the skill's default: a missing
key reads false. "on" only when the key is the boolean true. "unknown (<why>)"
whenever the verdict is not certain: the file cannot be read or parsed, the
key is not a boolean, or GATE_3_96_ENABLED is set to anything but a false
value (the skill's "wins when set truthy" has no code reader, so the model's
own lookup keeps that case). Never on/off from a file it could not read. Other
tiers, exit 3 and the stdin form print exactly what they printed before; the
line never changes an exit code.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

TIERS = ("routine", "standard", "deep")
SECONDS = {"routine": 75, "standard": 360, "deep": 2100}
RESEARCH = re.compile(r"\b(research\w*|design\w*|investigat\w*)\b", re.IGNORECASE)
CONFIG_FILE = SCRIPT_DIR.parent / "config" / "aspirations.yaml"   # _paths.CONFIG_DIR
GATE_ENV = "GATE_3_96_ENABLED"
ENV_NOT_SET = ("", "0", "false", "no", "off")
_ABSENT = object()


def estimate(goal: dict) -> dict:
    """The Phase 3.95 tier for one goal object."""
    recurring = bool(goal.get("recurring"))
    last = goal.get("outcome_class")
    if last == "routine_spark":
        last = "routine"
    if recurring and last in TIERS:
        return _out(last, "recurring: last outcome_class")

    verification = goal.get("verification") or {}
    checks = verification.get("checks") if isinstance(verification, dict) else None
    n_checks = len(checks) if isinstance(checks, list) else 0
    text = f"{goal.get('title') or ''} {goal.get('category') or ''}"
    if RESEARCH.search(text):
        return _out("deep", "research, design or investigate")
    if n_checks > 2:
        return _out("deep", f"{n_checks} verification checks")
    if recurring:
        return _out("routine", "recurring, no history, at most two checks")
    return _out("standard", "not recurring, at most two checks")


def _out(tier: str, basis: str) -> dict:
    return {"estimated_depth": tier, "estimated_seconds": SECONDS[tier], "basis": basis}


def _run(script: str, *args: str) -> subprocess.CompletedProcess:
    from _runtime_bash import bash_cmd  # guard-580/581: never a bare "bash"
    return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=120)


def _tail(proc) -> str:
    lines = (proc.stderr or "").strip().splitlines()
    return f"exit {proc.returncode}" + (f": {lines[-1][:200]}" if lines else "")


def read_goal(goal_id: str, source, run) -> tuple:
    """(goal, None) for exactly one live row of `source` (None: of either queue), else (None, reason)."""
    try:
        proc = run("aspirations-query.sh", "--goal-field", "id", goal_id, "--full")
    except Exception as exc:  # noqa: BLE001 - reported as unreadable, never a tier
        return None, f"query failed: {str(exc)[:200]}"
    if proc.returncode != 0:
        return None, f"query {_tail(proc)}"
    try:
        rows = json.loads(proc.stdout)
    except ValueError:
        return None, "query reply is not JSON"
    if not isinstance(rows, list):
        return None, "query reply is not a list"
    # A superseded stub (a re-homed goal's old copy) and an archived or evicted
    # row (`disposition`) are not the goal being executed.
    live = [r for r in rows if isinstance(r, dict) and source in (None, r.get("source"))
            and goal_id in (r.get("id"), r.get("goal_id"))
            and r.get("status") != "superseded" and not r.get("disposition")]
    if len(live) != 1:
        return None, f"{len(live)} live {source or 'world or agent'} rows for {goal_id}"
    return live[0], None


def apply(goal_id: str, source: str, run=None) -> tuple:
    """Phase 3.95 for one goal: (exit code, the one line to print)."""
    run = run or _run
    goal, why = read_goal(goal_id, source, run)
    if goal is None:
        return 3, f"depth: goal unreadable ({why}) - no estimate"
    est = estimate(goal)
    tier, sec = est["estimated_depth"], est["estimated_seconds"]
    line = f"depth: {tier} {sec}s ({est['basis']})"
    for field, value in (("estimated_depth", tier), ("estimated_seconds", str(sec))):
        try:
            proc = run("aspirations-update-goal.sh", "--source", source, goal_id, field, value)
        except Exception as exc:  # noqa: BLE001
            return 4, f"{line} NOT WRITTEN ({field} write failed: {str(exc)[:200]})"
        if proc.returncode != 0:
            return 4, f"{line} NOT WRITTEN ({field} write {_tail(proc)})"
    back, why = read_goal(goal_id, source, run)
    if back is None:
        return 4, f"{line} NOT WRITTEN (read-back: {why})"
    got = (back.get("estimated_depth"), back.get("estimated_seconds"))
    if got != (tier, sec):
        return 4, f"{line} NOT WRITTEN (read-back has {got[0]} {got[1]})"
    return 0, f"{line} written"


def gate2_line(config_file=None, environ=None) -> str:
    """Phase 3.96 Gate 2's verdict for a deep goal: one "Gate 2: on|off|unknown (<why>)" line."""
    env = os.environ if environ is None else environ
    path = Path(config_file) if config_file else CONFIG_FILE
    try:
        from _yaml_load import safe_load
        with open(path, encoding="utf-8") as f:
            cfg = safe_load(f)
    except Exception as exc:  # noqa: BLE001 - an unread file is never on or off
        return f"Gate 2: unknown (config unread: {type(exc).__name__}: {str(exc)[:160]})"
    if not isinstance(cfg, dict):
        return f"Gate 2: unknown (config unread: {path.name} is not a mapping)"
    section = cfg.get("anticipatory_reflection")
    if section is not None and not isinstance(section, dict):
        return "Gate 2: unknown (anticipatory_reflection is not a mapping)"
    value = (section or {}).get("enabled", _ABSENT)
    if value is True:
        return "Gate 2: on (core/config/aspirations.yaml anticipatory_reflection.enabled: true)"
    if value is not False and value is not _ABSENT:   # 0, "true", null: not the boolean
        return f"Gate 2: unknown (anticipatory_reflection.enabled is {str(value)[:40]!r}, not a boolean)"
    raw = env.get(GATE_ENV)
    if raw is not None and raw.strip().lower() not in ENV_NOT_SET:
        return f"Gate 2: unknown ({GATE_ENV}={raw[:40]} is set; the skill's own lookup decides)"
    flag = "false" if value is False else "absent, reads false"
    env_note = f"{GATE_ENV} unset" if raw is None else f"{GATE_ENV}={raw}"
    return ("Gate 2: off (core/config/aspirations.yaml anticipatory_reflection.enabled: "
            f"{flag}; {env_note})")


def main(argv=None, run=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv:
        ap = argparse.ArgumentParser(prog="depth-estimate.sh")
        ap.add_argument("--goal", required=True)
        ap.add_argument("--source", required=True, choices=["world", "agent"])
        ap.add_argument("--apply", action="store_true")
        try:
            args = ap.parse_args(argv)
        except SystemExit as exc:
            return 2 if exc.code else 0
        if not args.apply:
            print("depth-estimate: --goal needs --apply (the stdin form prints without writing)",
                  file=sys.stderr)
            return 2
        rc, line = apply(args.goal, args.source, run)
        print(line)
        if line.startswith("depth: deep "):   # exit 0 or 4; exit 3 prints no tier
            print(gate2_line())
        return rc
    try:
        goal = json.loads(sys.stdin.read())
    except ValueError:
        goal = None
    if not isinstance(goal, dict):
        print("depth-estimate: input is not a JSON object", file=sys.stderr)
        return 2
    print(json.dumps(estimate(goal)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
