#!/usr/bin/env python3
"""Working-memory entry check for the loop's Phase -1 (aspirations SKILL).

Phase -1 used to run `wm-read.sh --json` with no slot, which prints the WHOLE
working memory (every slot, slot_meta included) into the model's context on
every loop iteration, only so the model could judge whether "all slots are
null" and the memory needs wm-init.sh. This script makes that test and prints
one short line of JSON instead.

needs_init is true only when the memory is not initialized: the read answered
{} (no file), or the dump has no `slots` mapping. An initialized memory whose
slots are all empty does NOT need init. wm-init.sh writes a fresh template, so
running it there would change nothing but clear the top-level session_start
stamp that /start wrote and wm-reset preserves (g-115-2828).

A failed read is never a reason to initialize: wm-init.sh overwrites the file,
and a daemon hiccup must not wipe a live working memory. On a failed read
needs_init is false and the reason is in `error`.

Prints one JSON object:
  needs_init     bool
  slots          number of slots in the memory (0 when not initialized)
  slots_set      number of slots holding a non-empty value
  session_start  true when the top-level session_start stamp is set
  error          present only when the read failed or did not parse
Always exits 0.
"""

import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))


def default_run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True,
                       cwd=str(SCRIPT_DIR.parents[1]))
    return p.returncode, p.stdout, p.stderr


def _read_cmd():
    from _runtime_bash import bash_cmd
    return bash_cmd("core/scripts/wm-read.sh", "--json")


def _empty(v):
    return v is None or v == "" or v == [] or v == {}


def check(run=default_run):
    out = {"needs_init": False, "slots": 0, "slots_set": 0, "session_start": False}
    try:
        rc, so, se = run(_read_cmd())
    except Exception as e:  # noqa: BLE001 - fail-open by contract
        out["error"] = "wm-read.sh could not run: %s" % e
        return out
    if rc != 0:
        out["error"] = "wm-read.sh exited %d: %s" % (rc, (se or so).strip()[:200])
        return out
    try:
        data = json.loads(so or "")
    except ValueError:
        out["error"] = "wm-read.sh output did not parse as JSON (%d bytes)" % len(so or "")
        return out
    if not isinstance(data, dict):
        out["error"] = "wm-read.sh returned %s, not an object" % type(data).__name__
        return out
    slots = data.get("slots")
    if not isinstance(slots, dict):
        out["needs_init"] = True
        return out
    out["slots"] = len(slots)
    out["slots_set"] = sum(1 for v in slots.values() if not _empty(v))
    out["session_start"] = not _empty(data.get("session_start"))
    return out


def main():
    try:
        out = check()
    except Exception as e:  # noqa: BLE001 - fail-open by contract
        out = {"needs_init": False, "slots": 0, "slots_set": 0,
               "session_start": False, "error": "wm-entry-check failed: %s" % e}
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
