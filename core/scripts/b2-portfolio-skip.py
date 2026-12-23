#!/usr/bin/env python3
"""B2 "portfolio unchanged" skip for /aspirations-all-blocked, by script.

B2 told the model not to regenerate aspirations against an unchanged
portfolio: read loop_state, count goals_completed_this_session, skip when
b2_empty_at_completed equals that count, and after an empty generation write
the count back with a read-merge-write of the whole slot. That is a counter
compare and one key set; this script does both.

The count reads goals_completed_this_session as the counter it is (an int,
per _loop_state_defaults and loop-state-bump-counters) and still takes a
list's length, so either shape compares the same way.

Usage:
  b2-portfolio-skip.py check
      {"skip": bool, "completed_now": int|null, "empty_at": int|null}
      plus "unreadable": true when loop_state cannot be read (skip is then
      false: generation runs, as it did before the slot existed).
  b2-portfolio-skip.py mark-empty [--completed N]
      Sets loop_state.b2_empty_at_completed to N (missing, null or not a
      number: the count read now) by read-merge-write, keeping every other key.
      {"marked": int} or {"marked": null, "error": "..."}; fail-open, exit 0,
      since a missed mark only means the next idle cycle generates again.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

TIMEOUT = 60
KEY = "b2_empty_at_completed"


def _run(script, *args, stdin=None):
    from _runtime_bash import bash_cmd
    return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                          capture_output=True, text=True, timeout=TIMEOUT)


def read_loop_state():
    """loop_state as a dict, or None when it cannot be read."""
    try:
        p = _run("wm-read.sh", "loop_state", "--json")
        if p.returncode != 0:
            return None
        data = json.loads(p.stdout)
    except (ValueError, OSError, subprocess.TimeoutExpired):
        return None
    return data if isinstance(data, dict) else None


def completed_count(state):
    v = state.get("goals_completed_this_session")
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, list):
        return len(v)
    return 0 if v is None else None


def _as_int(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def check(state):
    if state is None:
        return {"skip": False, "completed_now": None, "empty_at": None, "unreadable": True}
    now = completed_count(state)
    empty_at = _as_int(state.get(KEY))
    return {"skip": now is not None and empty_at is not None and empty_at == now,
            "completed_now": now, "empty_at": empty_at}


def mark_empty(completed=None):
    state = read_loop_state()
    if state is None:
        return {"marked": None, "error": "loop_state unreadable"}
    n = completed if completed is not None else completed_count(state)
    if n is None:
        return {"marked": None, "error": "goals_completed_this_session is not a count"}
    state[KEY] = n
    try:
        p = _run("wm-set.sh", "loop_state", stdin=json.dumps(state))
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"marked": None, "error": str(e)[:200]}
    if p.returncode != 0:
        return {"marked": None, "error": ((p.stderr or p.stdout).strip()[:200] or f"exit {p.returncode}")}
    return {"marked": n}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="mode", required=True)
    sub.add_parser("check")
    m = sub.add_parser("mark-empty")
    m.add_argument("--completed", help="count from check; null or empty = read it now")
    args = ap.parse_args(argv)
    if args.mode == "check":
        out = check(read_loop_state())
    else:
        c = (args.completed or "").strip()
        out = mark_empty(int(c) if c.lstrip("-").isdigit() else None)
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
