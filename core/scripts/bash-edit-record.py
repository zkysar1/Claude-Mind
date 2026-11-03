#!/usr/bin/env python3
"""bash-edit-record.py -- the body of bash-edit-record.sh: log the neutral framework files a Bash call changed ( u12, u29).

The wrapper resolves the agent and the cursor window in bash, then starts this ONCE per Bash call. Before u12 the wrapper started two
interpreters (one only to read the session id and hash the command, the second for the work) and the second parsed the tail of the
edit log before it knew whether there was anything to compare with it. Since u29 the work is _bash_edit_record.record(), the function the
daemon's POST /v1/hooks/eval calls for this hook too: this file only reads the wrapper's settled values from the environment and the
window key from the payload on stdin.

Environment from the wrapper:
  LOGP  the agent's uncommitted-edits.jsonl          CUR / NOWE  the cursor and the current time, whole epoch seconds
  PROOT the project root                              SID         the session id (anything outside [A-Za-z0-9_-] is dropped)
  SDIR  core/scripts (for _bash_edit_record and what it imports)      SROOT  the agent's sessions/ directory
  KEYSRC=stdin  the window key is derived here from the hook payload on stdin (the wrapper read the session id from the payload's
                first key); otherwise KEY holds it, as the wrapper's own fallback interpreter printed it. The key can be '' (no window).

Fail-open (guard-141): anything that goes wrong here is the wrapper's `|| true`; nothing this file does may block the command.
"""
import json
import os
import sys

sys.path.insert(0, os.environ.get("SDIR", ""))
import _bash_edit_record as engine  # noqa: E402


def _stdin_key():
    """The window key of the command in the payload on stdin; '' when the payload or the command cannot be read."""
    try:
        return engine.payload_key(json.load(sys.stdin))
    except Exception:
        return ""


proot = os.environ["PROOT"]
logp = os.environ["LOGP"]
cur = int(os.environ["CUR"])
nowe = int(os.environ["NOWE"])
key = _stdin_key() if os.environ.get("KEYSRC") == "stdin" else os.environ.get("KEY", "")
engine.record(proot=proot, logp=logp, cur=cur, nowe=nowe, sid=os.environ.get("SID", ""), sroot=os.environ.get("SROOT", ""), key=key)
