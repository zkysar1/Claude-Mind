#!/usr/bin/env python3
"""Pick and register the all-blocked handler's backoff sleep (Step B7).

aspirations-all-blocked/SKILL.md Step B7 used to have the model do this by
hand: run dry-idle-tick.py and branch on its JSON, otherwise index the legacy
schedule with the in-context consecutive_blocked_sleeps, add one to it, work
out the wake time, set blocked_sleep_until, stamp the all-blocked marker,
append a diary row, and finally read loop_state, overlay the one counter and
write the whole slot back. Seven tool calls and some arithmetic, and the last
step is the read-merge-write the SKILL spends a paragraph warning about: a
whole-slot write from a stale snapshot clobbers what the quiescence gate wrote
this iteration. This script does all of it. Starting the sleep (B7.2) stays
with the model.

  run [--dry-run]
    1. dry-idle-tick.py --executable-count 0 --quiescence-decision denied.
       When it reports enabled and dry with a usable sleep_seconds, that is the
       sleep (source "dry_idle_tick"; B7.2 then prefixes DRY_SLEEP=1).
    2. Otherwise the legacy schedule BACKOFF_SCHEDULE = [300, 600, 1200, 1800],
       indexed by min(consecutive_blocked_sleeps, 3), read fresh from
       loop_state before the increment (so the first sleep is level 0).
    3. blocked_sleep_until = now + sleep.
    4. loop-state-bump-counters.py --all-blocked-sleep --sleep-seconds N
       --advance-blocked-sleeps: stamps the marker and adds one to
       consecutive_blocked_sleeps under the WM lock, touching nothing else.
    5. One execution-diary finding row.
    --dry-run runs none of these writes and does not run the tick (the tick
    persists its own streak), so it always shows the legacy pick.

Prints one JSON object: sleep_seconds, wake_at, source, dry_sleep_env
("DRY_SLEEP=1" or ""), level, consecutive_blocked_sleeps (after the
increment), errors. A failed write is listed in errors and the rest still run.
Always exits 0.
"""

import argparse
import json
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

TS = "%Y-%m-%dT%H:%M:%S"
BACKOFF_SCHEDULE = [300, 600, 1200, 1800]  # 5/10/20/30 min, the fail-open schedule


def _bash(script, *args):
    from _runtime_bash import bash_cmd
    return bash_cmd(script, *args)


def _py(script, *args):
    return [sys.executable, str(SCRIPT_DIR / script)] + list(args)


def default_run(cmd, stdin=None):
    proc = subprocess.run(cmd, input=stdin, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)
    return proc.returncode, proc.stdout, proc.stderr


def _tail(rc, so, se):
    return (se or so).strip()[-200:] or "rc %d" % rc


def _int(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def read_tick(run, errors):
    rc, so, se = run(_py("dry-idle-tick.py", "--executable-count", "0",
                         "--quiescence-decision", "denied"))
    lines = [l for l in (so or "").splitlines() if l.strip()]
    try:
        tick = json.loads(lines[-1]) if lines else None
    except ValueError:
        tick = None
    if rc != 0 or not isinstance(tick, dict):
        errors.append("dry-idle-tick: %s" % _tail(rc, so, se))
        return {}
    return tick


def read_blocked_sleeps(run, errors):
    rc, so, se = run(_bash("core/scripts/wm-read.sh", "loop_state", "--json"))
    if rc != 0:
        errors.append("loop_state: %s" % _tail(rc, so, se))
        return 0
    try:
        ls = json.loads(so.strip() or "null")
    except ValueError as exc:
        errors.append("loop_state: not JSON (%s)" % exc)
        return 0
    signals = (ls or {}).get("signals") if isinstance(ls, dict) else None
    n = _int((signals or {}).get("consecutive_blocked_sleeps", 0)) if isinstance(signals, dict) else 0
    return max(n or 0, 0)


def plan(tick, blocked_sleeps):
    """(sleep_seconds, source, level) from the tick result and the pre-increment counter."""
    secs = _int(tick.get("sleep_seconds"))
    if tick.get("enabled") is True and tick.get("dry") is True and secs and secs > 0:
        return secs, "dry_idle_tick", _int(tick.get("streak"))
    level = min(blocked_sleeps, len(BACKOFF_SCHEDULE) - 1)
    return BACKOFF_SCHEDULE[level], "legacy", level


def run_b7(run=default_run, now=None, dry_run=False):
    now = now or datetime.now()
    errors = []
    tick = {} if dry_run else read_tick(run, errors)
    before = read_blocked_sleeps(run, errors)
    secs, source, level = plan(tick, before)
    wake_at = (now + timedelta(seconds=secs)).strftime(TS)
    out = {"sleep_seconds": secs, "wake_at": wake_at, "source": source,
           "dry_sleep_env": "DRY_SLEEP=1" if source == "dry_idle_tick" else "",
           "level": level, "consecutive_blocked_sleeps": before + 1}
    if dry_run:
        out["dry_run"] = True
        out["errors"] = errors
        return out
    writes = [
        ("blocked_sleep_until", _bash("core/scripts/wm-set.sh", "blocked_sleep_until"), json.dumps(wake_at)),
        ("loop-state-bump-counters", _py("loop-state-bump-counters.py", "--all-blocked-sleep",
                                         "--sleep-seconds", str(secs), "--advance-blocked-sleeps"), None),
        ("execution-diary", _bash("core/scripts/execution-diary.sh", "append"),
         json.dumps({"entry_type": "finding",
                     "content": "B7: backoff sleep %ds, blocked_sleep_until=%s" % (secs, wake_at)})),
    ]
    for name, cmd, stdin in writes:
        rc, so, se = run(cmd, stdin=stdin)
        if rc != 0:
            errors.append("%s: %s" % (name, _tail(rc, so, se)))
    out["errors"] = errors
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    try:
        out = run_b7(dry_run=a.dry_run)
    except Exception as exc:  # keep the always-exit-0 contract
        out = {"errors": ["unexpected: %s" % exc]}
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
