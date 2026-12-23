#!/usr/bin/env python3
"""The learning gate's cadence checks, by script: one line the model acts on.

iteration-close-digest.md § LEARNING-GATE had the model work out three cadence
tests by hand on every close: periodic reflection when the session's close count
is a multiple of 5, the full-cycle obligation on 15 productive goals, and the
memory-curation scan when the close count is a multiple of 20 (the scan the
model then ran itself). Each is a modulo over a counter bash already owns. This
script reads the counters once, runs the two scripts the checks lead to, and
prints one line.

The counters are the per-close ints in the WM `loop_state` slot:
  goals_completed_this_session    every close, recurring re-closes included
                                  (loop-state-bump-counters.py --recurring false
                                  at state-update; recurring-loop-state-mutate.py
                                  for recurring closes, before the close phases)
  productive_goals_this_session   the deep closes among those, same writers
Both are bumped BEFORE learning-gate runs, so this reads the post-close value
and never adds one. Not `loop_state.goals_completed` / `productive_goals`
(distinct goals, once per goal id per session), and not the top-level
`goals_completed_this_session` LIST: productivity_gate_ratios.py states the same
units. A counter that is missing, not an int (a list is refused rather than
measured), negative, or 0 at learning-gate (this close was not counted) is
unreadable.

  periodic-reflection  DUE when closes > 0 and closes % 5 == 0
  full-cycle           reflection-obligation.sh --productive P (skip, fire, or
                       defer to the agents that posted on coordination)
  curation-scan        runs memory-curation-scan.sh when closes > 0 and
                       closes % 20 == 0 and prints its counts (advisory; it
                       never retires anything, guard-707)

Output: one line starting `[iteration-close] cadence:` that ends with what the
model must still do. Exit 0 when every check was decided; exit 1 when any part
is unreadable or failed, and that part prints UNREADABLE / UNKNOWN / FAILED
with the check to make by hand. It never prints not-due from a failed read.

Usage: learning-gate-cadence.sh [--selftest]
"""
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

PERIODIC_EVERY = 5
CURATION_EVERY = 20
PREFIX = "[iteration-close] cadence:"
BY_HAND = ("check by hand: periodic reflection every %d closes, "
           "reflection-obligation.sh --productive <productive_goals_this_session>, "
           "memory-curation-scan.sh every %d closes") % (PERIODIC_EVERY, CURATION_EVERY)


def _run(script, *args, timeout=120):
    from _runtime_bash import bash_cmd
    return subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=timeout)


def read_loop_state(run=None):
    """(loop_state dict, None) or (None, reason)."""
    try:
        p = (run or _run)("wm-read.sh", "loop_state", "--json")
    except (OSError, subprocess.TimeoutExpired) as e:
        return None, "wm-read failed: %s" % str(e)[:80]
    if p.returncode != 0:
        return None, "wm-read exit %d" % p.returncode
    try:
        data = json.loads(p.stdout)
    except ValueError:
        return None, "wm-read output not JSON"
    if not isinstance(data, dict):
        return None, "loop_state is %s, not an object" % type(data).__name__
    return data, None


def counter(state, key):
    """(int, None) or (None, reason). A list is refused, not measured."""
    v = state.get(key)
    if v is None:
        return None, "%s missing" % key
    if isinstance(v, bool) or not isinstance(v, int):
        return None, "%s is a %s, not the int counter" % (key, type(v).__name__)
    if v < 0:
        return None, "%s is negative" % key
    return v, None


def full_cycle(productive, run=None):
    """(field text, still-to-do or None, ok)."""
    try:
        p = (run or _run)("reflection-obligation.sh", "--productive", str(productive))
        out = json.loads(p.stdout) if p.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        out = None
    verdict = out.get("verdict") if isinstance(out, dict) else None
    if verdict == "skip":
        return "skip", None, True
    if verdict == "defer":
        return "defer(%s)" % ",".join(out.get("authors") or []), None, True
    if verdict == "fire":
        note = " board unreadable" if out.get("board_unreadable") else ""
        return ("fire(%s productive%s)" % (out.get("cadence"), note),
                "/review-hypotheses --learn then /reflect --full-cycle", True)
    return ("UNKNOWN (reflection-obligation gave no verdict)",
            "reflection-obligation.sh --productive %d and act on its verdict" % productive, False)


def curation(run=None):
    """(field text, still-to-do or None, ok) for a scan that is due."""
    try:
        p = (run or _run)("memory-curation-scan.sh", timeout=1260)
        out = json.loads(p.stdout) if p.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, ValueError):
        out = None
    if not isinstance(out, dict):
        return "FAILED", "memory-curation-scan.sh by hand", False
    parts = []
    for store, s in (out.get("stores") or {}).items():
        if not isinstance(s, dict) or "error" in s:
            parts.append("%s error" % store)
        else:
            parts.append("%s zero-hit=%s never=%s" % (
                store, s.get("zero_hit_high_exposure_count"), s.get("never_retrieved_count")))
    if not out.get("written"):
        parts.append("not written: %s" % out.get("reason", "?"))
    return "ran(%s)" % "; ".join(parts), None, True


def render(state, reason, run=None):
    """(line, exit code)."""
    if state is None:
        return "%s UNREADABLE (%s) - %s" % (PREFIX, reason, BY_HAND), 1
    closes, why = counter(state, "goals_completed_this_session")
    if why is None and closes == 0:
        why = "goals_completed_this_session is 0 at learning-gate (this close not counted)"
    if why:
        return "%s UNREADABLE (%s) - %s" % (PREFIX, why, BY_HAND), 1
    productive, pwhy = counter(state, "productive_goals_this_session")
    ok, todo = True, []
    fields = ["closes=%d productive=%s" % (closes, productive if pwhy is None else "?")]
    if closes % PERIODIC_EVERY == 0:
        fields.append("periodic-reflection=DUE")
        todo.append("the 5 reflection questions")
    else:
        fields.append("periodic-reflection=not-due")
    if pwhy:
        ok = False
        fields.append("full-cycle=UNKNOWN (%s)" % pwhy)
        todo.append("reflection-obligation.sh --productive <productive_goals_this_session>")
    else:
        text, do, good = full_cycle(productive, run)
        ok = ok and good
        fields.append("full-cycle=" + text)
        if do:
            todo.append(do)
    if closes % CURATION_EVERY == 0:
        text, do, good = curation(run)
        ok = ok and good
        fields.append("curation-scan=" + text)
        if do:
            todo.append(do)
    else:
        fields.append("curation-scan=not-due")
    line = "%s %s | still to do: %s" % (PREFIX, " | ".join(fields),
                                       "; ".join(todo) if todo else "nothing")
    return line, 0 if ok else 1


def _selftest():
    class P:
        def __init__(self, out, rc=0):
            self.stdout, self.returncode = out, rc

    calls = []

    def run(script, *args, **kw):
        calls.append(script)
        if script == "reflection-obligation.sh":
            return P(json.dumps({"verdict": "fire", "cadence": 15}))
        return P(json.dumps({"written": True, "stores": {
            "reasoning-bank": {"zero_hit_high_exposure_count": 2, "never_retrieved_count": 9}}}))

    line, rc = render({"goals_completed_this_session": 20,
                       "productive_goals_this_session": 15}, None, run)
    assert rc == 0 and calls == ["reflection-obligation.sh", "memory-curation-scan.sh"], calls
    assert "periodic-reflection=DUE" in line and "fire(15 productive)" in line, line
    assert "ran(reasoning-bank zero-hit=2 never=9)" in line, line
    line, rc = render({"goals_completed_this_session": [1, 2, 3, 4, 5]}, None, run)
    assert rc == 1 and "UNREADABLE" in line and "not-due" not in line, line
    print("learning-gate-cadence selftest: ok")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv == ["--selftest"]:
        _selftest()
        return 0
    if argv:
        print("usage: learning-gate-cadence.sh [--selftest]", file=sys.stderr)
        return 2
    state, reason = read_loop_state()
    line, rc = render(state, reason)
    print(line)
    return rc


if __name__ == "__main__":
    sys.exit(main())
