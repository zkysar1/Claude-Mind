#!/usr/bin/env python3
"""session-status: the four session values in one read.

/respond Steps 1-2 and Tiers 1/3 read persona, state and mode, and the State
Reporting line of .claude/rules/user-interaction.md also needs loop-active.
That was four separate calls. This script runs the same four canonical readers
and prints their answers on the State Reporting line:

    session-status.sh          State: IDLE | Mode: assistant | Persona: ON | Loop: INACTIVE
    session-status.sh --json   {"loop": "INACTIVE", "mode": "assistant", "persona": "ON", "state": "IDLE"}

The readers:
    State    session-state-get.sh
    Mode     session-mode-get.sh
    Persona  session-persona-get.sh
    Loop     session-signal-exists.sh loop-active

Each value is what its reader printed, with two mappings: persona true/false
becomes ON/OFF, and the loop reader's exit 0/1 becomes ACTIVE/INACTIVE. Every
other reader answer passes through unchanged: NO_AGENT and UNINITIALIZED from
the state reader, `reader` from the mode reader when no agent-mode file exists
(that reader's own default), `unset` or `no_agent` from the persona reader.
When the state reader prints NO_AGENT the loop field is NO_AGENT too, because
the signal reader has no answer without a bound agent and exits 1 with an
error.

It never writes: it runs only the four readers, and they only read.

A failed read is never filled in. When a reader exits nonzero, prints nothing,
times out or cannot be started (for the loop reader: exits other than 0 or 1,
or exits 1 with an error on stderr), its field prints as `unknown`, the reader's
error goes to stderr, and the script exits 1. Exit 0 means all four were read.

--persona adds the `persona:` mapping of agents/<agent>/profile.yaml (the bound
agent, MIND_AGENT), which /respond Steps 3a and 3b used to Read by hand:

    session-status.sh --persona          State: ... | Loop: INACTIVE
                                         Persona settings: tone=direct, verbosity=concise, ...
    session-status.sh --persona --json   adds "persona_settings": {...}

Every key of the mapping is printed as the file holds it, in file order; nothing
is filled in. On NO_AGENT or UNINITIALIZED it prints `Persona settings: n/a`
(respond does not apply a persona there). An unreadable or unparseable profile,
or one with no `persona:` mapping, prints `Persona settings: unknown (<why>)`
(JSON: "unknown"), names it on stderr and exits 1, under the rule above: never
the framework defaults and never an empty persona. Without --persona the output
and the reads are what they were before the flag existed.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _runtime_bash import bash_cmd  # noqa: E402

TIMEOUT = 30
UNKNOWN = "unknown"
NA = "n/a"
PERSONA_DISPLAY = {"true": "ON", "false": "OFF"}

STATE_READER = "session-state-get.sh"
MODE_READER = "session-mode-get.sh"
PERSONA_READER = "session-persona-get.sh"
LOOP_READER = "session-signal-exists.sh"


def run_reader(script, *args):
    """Run one reader; return (rc, stdout, stderr). Never raises."""
    try:
        p = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), capture_output=True,
                           text=True, timeout=TIMEOUT)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {TIMEOUT}s"
    except (OSError, ValueError) as e:
        return 127, "", str(e)


def _detail(script, rc, err):
    err = (err or "").strip()
    return f"{script} exited {rc}" + (f": {err}" if err else "")


def _value(runner, script, errors):
    """The reader's trimmed one-line answer, or None (with an error) on failure."""
    rc, out, err = runner(script)
    val = (out or "").strip()
    if rc != 0:
        errors.append(_detail(script, rc, err))
        return None
    if not val or "\n" in val:
        errors.append(f"{script} printed {'nothing' if not val else 'more than one line'}")
        return None
    return val


def read_status(runner=run_reader):
    """Return ({state, mode, persona, loop}, [errors]). A failed field is `unknown`."""
    errors = []
    state = _value(runner, STATE_READER, errors)
    mode = _value(runner, MODE_READER, errors)
    persona = _value(runner, PERSONA_READER, errors)
    if state == "NO_AGENT":
        loop = "NO_AGENT"
    else:
        rc, _out, err = runner(LOOP_READER, "loop-active")
        if rc == 0:
            loop = "ACTIVE"
        elif rc == 1 and not (err or "").strip():
            loop = "INACTIVE"
        else:
            errors.append(_detail(LOOP_READER + " loop-active", rc, err))
            loop = None
    status = {
        "state": state or UNKNOWN,
        "mode": mode or UNKNOWN,
        "persona": PERSONA_DISPLAY.get(persona, persona) if persona else UNKNOWN,
        "loop": loop or UNKNOWN,
    }
    return status, errors


def _bound_profile_path():
    """agents/<agent>/profile.yaml of the bound agent, or None when none is bound."""
    from _paths import AGENT_DIR  # only --persona needs the agent dir
    return Path(AGENT_DIR) / "profile.yaml" if AGENT_DIR else None


def read_persona(state, profile_path=_bound_profile_path):
    """Return (settings, why): settings is the persona mapping, NA or UNKNOWN."""
    if state in ("NO_AGENT", "UNINITIALIZED"):
        return NA, None
    try:
        path = profile_path()
    except Exception as e:  # noqa: BLE001 - any resolver failure is an unknown, never a default
        return UNKNOWN, f"agent dir not resolved ({type(e).__name__}: {e})"
    if path is None:
        return UNKNOWN, "no agent dir resolved (MIND_AGENT unset)"
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, ValueError) as e:
        return UNKNOWN, f"{path} unreadable ({getattr(e, 'strerror', None) or type(e).__name__})"
    try:
        import yaml
        data = yaml.safe_load(text)
    except Exception as e:  # noqa: BLE001 - a parse failure is an unknown
        return UNKNOWN, f"{path} does not parse ({type(e).__name__})"
    persona = data.get("persona") if isinstance(data, dict) else None
    if not isinstance(persona, dict) or not persona:
        return UNKNOWN, f"{path} has no persona: mapping"
    return persona, None


def _setting(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str) and value.strip() and not any(c in value for c in ",=\n"):
        return value
    return json.dumps(value, default=str)


def format_persona(settings, why):
    if settings in (NA, UNKNOWN):
        return f"Persona settings: {settings}" + (f" ({why})" if why else "")
    return "Persona settings: " + ", ".join(f"{k}={_setting(v)}" for k, v in settings.items())


def format_line(status):
    return (f"State: {status['state']} | Mode: {status['mode']} | "
            f"Persona: {status['persona']} | Loop: {status['loop']}")


def main(argv=None, runner=run_reader, profile_path=_bound_profile_path):
    ap = argparse.ArgumentParser(
        description="Print state, mode, persona and loop-active in one line (read-only).")
    ap.add_argument("--json", action="store_true",
                    help="print the four fields as JSON instead of the State Reporting line")
    ap.add_argument("--persona", action="store_true",
                    help="also print the persona: settings of agents/<agent>/profile.yaml")
    args = ap.parse_args(argv)
    status, errors = read_status(runner)
    if args.persona:
        settings, why = read_persona(status["state"], profile_path)
        if settings == UNKNOWN:
            errors.append(f"persona settings: {why}")
    for e in errors:
        print(f"[session-status] {e}", file=sys.stderr)
    if not args.persona:
        print(json.dumps(status, sort_keys=True) if args.json else format_line(status))
    elif args.json:
        print(json.dumps({**status, "persona_settings": settings}, sort_keys=True, default=str))
    else:
        print(format_line(status) + "\n" + format_persona(settings, why))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
