#!/usr/bin/env python3
"""PreToolUse ADVISORY: a worker Body that has held no unit for a while after its own close or release.

THE CLASS (g-115-16436). After a worker Body closes or releases its unit, its next step is worker-loop Phase 1
(claim-top), which selects and claims the next one in one call. Measured on eleven worker Bodies over the 24 h to
2026-11-28T11:30Z (transcript metadata: call heads, counts, sizes): 61 closes and releases, 1,295 minutes from each
to the Body's next selection call, and 22 of those gaps over 15 minutes, which spent 720 minutes past that mark
(median 20). In the long ones the Body re-read, re-verified or re-closed the unit it had let go, or sent sub-agents
to find a unit it did not hold, and most crossed a compaction, after which the close's own NEXT line was out of
view. What it lacked at that moment was the plain fact: you hold nothing, and the next step is Phase 1.

THE SIGNAL. body_progress.py's stamp, agents/<agent>/sessions/<sid>/body-progress, names the Body's last act on a
unit: claim, release, close or resume. Its mtime is when that act happened (the stamp is replaced whole on every
write), which keeps the age free of the writer's and this reader's time zones. A close or a release AFTER_S or
more ago is the stretch this answers; a claim or a resume never is. Only a worker Body counts: a session whose
body-manifest.yaml reads role worker and body_state active. A parked Body waits by design (parked-body-gate.py).

THE RATE. One emission per REPEAT_S, and a selection call (Phase 1, the walk, the cycle preamble, a claim by hand
or the worker-loop skill) restarts the wait, so a Body that selects and finds nothing is not reminded again for
AFTER_S. The state lives beside the stamp, in STATE_FILENAME, and a new stamp starts it over.

SUB-AGENTS. The vessel runs a sub-agent's tool hooks under the parent's session id with agent_id set, and Claude
Code sends agent_id only from inside a sub-agent too, so a sub-agent sent to find a unit its Body already let go
reads the same fact, worded for it: stop and report, and claim nothing from there.

TRIAL (2026-11-28). Active only where TRIAL_FILENAME exists in the agent's state dir (agents/<agent>/session/).

ADVISORY, NEVER BLOCKING. Fail open on any error (guard-591): the call always runs.
"""

import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from hook_helpers import approve_no_mutation, emit_advisory, stdin_json_or_approve
except Exception:
    sys.exit(0)

AFTER_S = 900
REPEAT_S = 900
TRIAL_FILENAME = "claimless-advisory-trial"
STATE_FILENAME = "claimless-advisory.json"
STAMP_FILENAME = "body-progress"
MANIFEST_FILENAME = "body-manifest.yaml"
CLAIMLESS_KINDS = ("close", "release")

# A selection call: worker-loop Phase 1 (claim-top), the walk, the cycle preamble, or a claim by hand. Only an
# INVOKED script counts, so reading one (sed, grep, cat) or naming it in a find does not.
SELECTION = re.compile(
    r"(?:^|[;&|(]\s*|\b(?:bash|sh|exec|timeout\s+\d+)\s+)(?:\S*/)?(?:worker-cycle-preamble\.sh|aspirations-claim\.sh)\b"
    r"|\b(?:python3?|py(?:\s+-3)?)\s+(?:-\S+\s+)*\S*worker_execute\.py\s+(?:claim-top|select-walk)\b",
    re.M)
_MANIFEST_FIELD = re.compile(r"^(role|body_state):\s*['\"]?([A-Za-z_-]+)['\"]?\s*$")

SETTLED = {
    "close": "That unit is closed, so it needs no re-read, re-verify, second close or search.",
    "release": "That unit is back in the pool with your note, so it needs nothing more from this session.",
}
MAIN_TEXT = (
    "[claimless advisory] This Body has held no unit for {age} min: its last act on one was a {kind} at {at}Z{sel}. "
    "{settled} Next is worker-loop Phase 1: `py -3 core/scripts/worker_execute.py claim-top --top 10` (foreground). "
    "It prints HELD <id> if this session does hold a unit, and otherwise claims the top one. "
    "ADVISORY ONLY: your call is running.")
SUB_TEXT = (
    "[claimless advisory] The Body you work for has held no unit for {age} min: its last act on one was a {kind} "
    "at {at}Z. If your task is to find, verify or re-close that unit, it is already settled: stop and say so in your "
    "report. Claim nothing from here; the parent's next step is worker-loop Phase 1 (claim-top). "
    "ADVISORY ONLY: your call is running.")


def manifest_fields(path):
    """role and body_state from a Body manifest: top-level scalars, so no YAML parser on the hook path."""
    out = {}
    with open(path, encoding="utf-8") as fh:
        for i, line in enumerate(fh):
            if i >= 64:
                break
            m = _MANIFEST_FIELD.match(line.rstrip("\r\n"))
            if m:
                out[m.group(1)] = m.group(2)
    return out


def is_selection(tool_name, tool_input):
    """True for a call that selects or claims the next unit."""
    if not isinstance(tool_input, dict):
        return False
    if tool_name in ("Bash", "bash"):
        return bool(SELECTION.search(str(tool_input.get("command") or "")))
    if tool_name in ("Skill", "use_skill"):
        return str(tool_input.get("skill") or "").strip() == "worker-loop"
    return False


def _trial_armed(session_dir):
    from _agents import SESSION_DIRNAME
    agent_dir = os.path.dirname(os.path.dirname(os.path.abspath(session_dir)))
    return os.path.isfile(os.path.join(agent_dir, SESSION_DIRNAME, TRIAL_FILENAME))


def _load_state(path):
    try:
        with open(path, encoding="utf-8") as fh:
            state = json.load(fh)
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def _save_state(path, state):
    tmp = "%s.tmp.%d" % (path, os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(state, fh)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def decide(session_dir, tool_name, tool_input, in_subagent, now=None):
    """The advisory for this call, or None. Records selections and emissions in the state file."""
    now = time.time() if now is None else now
    stamp = os.path.join(session_dir, STAMP_FILENAME)
    with open(stamp, encoding="utf-8") as fh:
        parts = fh.readline().split()
    if len(parts) < 2 or parts[1] not in CLAIMLESS_KINDS:
        return None
    kind = parts[1]
    since = os.stat(stamp).st_mtime
    fields = manifest_fields(os.path.join(session_dir, MANIFEST_FILENAME))
    if fields.get("role") != "worker" or fields.get("body_state") != "active":
        return None
    if not _trial_armed(session_dir):
        return None
    state_path = os.path.join(session_dir, STATE_FILENAME)
    state = _load_state(state_path)
    if state.get("since") != since:
        state = {"since": since}
    if is_selection(tool_name, tool_input):
        state["selection"] = now
        _save_state(state_path, state)
        return None
    selection = float(state.get("selection") or 0)
    if now - max(since, selection) < AFTER_S:
        return None
    if now - float(state.get("emitted") or 0) < REPEAT_S:
        return None
    state["emitted"] = now
    _save_state(state_path, state)
    fill = {"age": int((now - since) // 60), "kind": kind, "at": time.strftime("%H:%M", time.gmtime(since))}
    if in_subagent:
        return SUB_TEXT.format(**fill)
    sel = "; its last selection call ran %d min ago" % int((now - selection) // 60) if selection else ""
    return MAIN_TEXT.format(sel=sel, settled=SETTLED[kind], **fill)


def main():
    session_dir = os.environ.get("CLAIMLESS_SESSION_DIR", "")
    if not session_dir or not os.path.isdir(session_dir):
        approve_no_mutation()
    payload = stdin_json_or_approve()
    if not isinstance(payload, dict):
        approve_no_mutation()
    try:
        text = decide(session_dir, payload.get("tool_name"), payload.get("tool_input"),
                      bool(payload.get("agent_id")))
    except Exception:
        approve_no_mutation()
    if not text:
        approve_no_mutation()
    emit_advisory(text)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        sys.exit(0)
