#!/usr/bin/env python3
"""_wm_stamp — ONE shared cadence/seen stamp writer for the detector scripts.

g-115-15318. Three scripts (scar-tissue-check.py, completed-not-closed-triage.py,
guardrail-protocol-conflict-check.py) each carried a PRIVATE copy of the same
helper: `_wm_set(slot, value)` shelled to `wm.py set` as a subprocess with
timeout=10, and `except Exception` printed one stderr line and RETURNED. Each
used the stamp as its cadence or seen record, so a stamp that did not land made
the next precheck treat the cadence as crossed again and re-fire — the observed
2026-11-19 scar-tissue double-post. The swallowed-exception shape is exactly the
class rb-922 names: silent fail-open exceptions in subprocess wrappers mask
broken integrations.

THE CONTRACT

    wm_set_checked(tag, slot, value, goal_id=None) -> bool

Writes the slot through the DAEMON-BACKED writer — the same POST /v1/wm/set
endpoint the wm-set.sh wrapper uses, called in-process via _rt.rt_call (no
subprocess, no 10 s kill switch of its own; the daemon call carries the normal
RT_CURL_TIMEOUT bound) — then READS THE SLOT BACK:

  * write ok and read-back matches          -> True
  * write raised but read-back shows the
    value LANDED anyway                      -> True. This is the case the
    swallowed timeout used to misread as a miss: the write can commit after
    the client gives up, and treating that as failure re-fired the whole
    cadence. The read-back is what separates "did not land" from "landed
    late", so a second run does not re-post findings the first run posted.
  * anything else (write failed and value
    is NOT in the store)                     -> False, and BEFORE returning
    False the helper has already:
      1. printed one diagnostic line to stderr, and
      2. appended one execution-diary line (entry_type "failure") so the
         miss survives the terminal nobody greps.
    It then raises SystemExit(3): a stamp whose loss silently re-posts the
    findings is the defect this replaces, so a failed stamp is a NON-ZERO
    exit, not a shrug. Callers that want the boolean without the exit can
    catch SystemExit; the detector scripts deliberately do not.

The cadence LOGIC (what fires, what the slot means) is not at fault and is not
touched here: this helper only changes how the stamp is written and how a lost
stamp is surfaced.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from _runtime_bash import bash_cmd

# Project root: this file lives in core/scripts/, so root is two levels up.
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_DIARY_SCRIPT = _PROJECT_ROOT / "core" / "scripts" / "execution-diary.sh"


def _diary_line(goal_id: str, tag: str, slot: str, detail: str) -> None:
    """Append one execution-diary 'failure' line. NEVER raises: the diary is
    the breadcrumb, and a diary outage must not mask the stamp failure that
    this helper is already surfacing."""
    try:
        from datetime import datetime

        entry = {
            "entry_type": "failure",
            "goal_id": goal_id or os.environ.get("MIND_GOAL_ID", ""),
            "content": ("[%s] stamp write FAILED for slot %s — %s"
                        % (tag, slot, detail)),
            "timestamp": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        }
        subprocess.run(
            bash_cmd(str(_DIARY_SCRIPT), "append"),
            input=json.dumps(entry), capture_output=True, text=True,
            timeout=30,
        )
    except Exception:
        pass


def wm_set_checked(tag: str, slot: str, value, goal_id: str = None,
                   exit_on_failure: bool = True) -> bool:
    """Write `slot` = `value` through the daemon, read it back, surface loss.

    Returns True when the value is confirmed in the store (or landed late).
    On confirmed loss: stderr diagnostic + execution-diary line, then
    SystemExit(3) unless exit_on_failure=False.
    """
    import _rt

    payload = json.dumps(value)
    write_err = None
    try:
        _rt.rt_call("POST", "/v1/wm/set",
                    query={"slot": slot}, body=payload)
    except Exception as e:  # broad on purpose: ANY write-side failure reads
        write_err = e       # as "unconfirmed" until the read-back decides.

    landed = False
    try:
        raw = (_rt.wm_read(slot=slot, as_json=True) or "").strip()
        if raw and raw != "null":
            landed = json.loads(raw) == value
    except Exception:
        landed = False

    if landed:
        # Write ok + match, OR write raised but the value is demonstrably in
        # the store (landed late). Either way the stamp is durable: no loss.
        return True

    detail = "write error: %s; read-back did not match" % (
        write_err if write_err is not None else "no error (2xx) but value absent")
    print("[%s] STAMP FAILED for slot %s — %s" % (tag, slot, detail),
          file=sys.stderr)
    _diary_line(goal_id or "", tag, slot, detail)
    if exit_on_failure:
        raise SystemExit(3)
    return False