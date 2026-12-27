#!/usr/bin/env python3
"""Make /prime Phase 0.5's three startup calls and print each one's result.

/prime Phase 0.5 had the model make three calls in a fixed order, none taking
anything the model decides. This script makes the same calls, with no
arguments, in the same order, from the repo root:

  bash core/scripts/session-state-get.sh   printed as state=<value>, first
  bash core/scripts/validate-paths.sh      the L3 path validator (g-115-35)
  bash core/scripts/lane-pin-review.sh     the lane-pin review surface (g-115-5901)

Output, one block per call, each call made whatever the others did:

  state=<value>                       the line the skill's echo printed; then
                                      anything the read wrote to stderr
  == validate-paths (rc N) ==         then its output (stderr merged)
  == lane-pin-review (rc N) ==        then its output, or "(no output)"

A call that cannot start prints "<step>: not run (<reason>)". A call that
exits non-zero, times out, or prints what this script cannot read prints
"<step>: unknown (<reason>)" in place of its line or header, then whatever it
printed, indented for the state read. That is: a state read that is not one
word on stdout with rc 0 (no state= line is printed, so an empty or failed read
is never taken for a state); a validator with no ">> L3 PATH VALIDATOR:"
summary line; a lane-pin review that crashed or could not read its registry
(its own "no review state known" line). The validator's warnings are its
result, not a failure. Nothing here blocks: all three calls are fail-open, and
the model, not this script, takes the NO_AGENT and UNINITIALIZED branches.

Usage: prime-entry.py
Exit 0 always. Rationale: core/config/rationale/prime-entry.md.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SCRIPT_DIR))

TIMEOUT = 60
STATE = "session-state-get.sh"
VALIDATE = "validate-paths.sh"
LANE_PIN = "lane-pin-review.sh"
STEPS = (STATE, VALIDATE, LANE_PIN)

_ONE_WORD = re.compile(r"^\S+$")
_VP_SUMMARY = re.compile(r"^>> L3 PATH VALIDATOR: (?:ok|\d+ warning\(s\))")
_LPR_UNREAD = "[lane-pin-review] could not read the pin registry"
_TRACEBACK = "Traceback (most recent call last)"


def _run(script, merge):
    """One call, as the skill made it: bash core/scripts/<script>, no arguments."""
    from _runtime_bash import bash_cmd
    # _platform.sh exported MSYS_NO_PATHCONV=1 for this script's own start; the
    # skill's calls ran without it.
    env = {k: v for k, v in os.environ.items() if k != "MSYS_NO_PATHCONV"}
    return subprocess.run(bash_cmd(Path("core/scripts") / script), cwd=PROJECT_ROOT,
                          stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT if merge else subprocess.PIPE,
                          text=True, encoding="utf-8", errors="replace", env=env,
                          timeout=TIMEOUT)


def _call(run, script, merge):
    """(completed process, None), or (None, the verdict line's text)."""
    name = script[:-3]
    try:
        return run(script, merge), None
    except subprocess.TimeoutExpired:
        return None, f"{name}: unknown (timed out after {TIMEOUT}s)"
    except OSError as e:
        return None, f"{name}: not run ({str(e)[:100]})"


def _lines(text):
    return (text or "").splitlines()


def _state(run):
    p, verdict = _call(run, STATE, False)
    if p is None:
        return [verdict]
    out, err = _lines(p.stdout), _lines(p.stderr)
    if p.returncode != 0:
        reason = f"rc {p.returncode}"
    elif not out:
        reason = "rc 0, empty output"
    elif len(out) != 1 or not _ONE_WORD.match(out[0]):
        reason = "rc 0, not one word"
    else:
        return [f"state={out[0]}"] + err
    return [f"session-state-get: unknown ({reason})"] + ["  " + ln for ln in out + err]


def _block(run, script, unreadable):
    name = script[:-3]
    p, verdict = _call(run, script, True)
    if p is None:
        return [verdict]
    out = _lines(p.stdout)
    reason = f"rc {p.returncode}" if p.returncode != 0 else unreadable(out)
    head = f"{name}: unknown ({reason})" if reason else f"== {name} (rc 0) =="
    return [head] + (out or ["(no output)"])


def _validate_unreadable(out):
    if not any(_VP_SUMMARY.match(ln) for ln in out):
        return "rc 0, no summary line"
    return None


def _lane_pin_unreadable(out):
    if any(_TRACEBACK in ln for ln in out):
        return "rc 0, crashed"
    if any(ln.startswith(_LPR_UNREAD) for ln in out):
        return "rc 0, pin registry not read"
    return None


def render(run):
    """Every line to print, the three calls made in order."""
    return (_state(run)
            + _block(run, VALIDATE, _validate_unreadable)
            + _block(run, LANE_PIN, _lane_pin_unreadable))


def main(argv=None) -> int:
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args(argv)
    for line in render(_run):
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
