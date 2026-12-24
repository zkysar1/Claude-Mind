#!/usr/bin/env python3
# IRREDUCIBLY LOCAL -- per-tool-call hook hot path: the dispatcher imports this under python -S. Standard library only;
# never import _paths here (it needs yaml and writes a warning when no agent is bound), never add a remote hop.
"""The PreToolUse presence tick, answered in the dispatcher's own process (hook_inprocess.py; , ).

Before a tool call presence-tick.sh only calls _shared_tick.maybe_tick and prints nothing (g-375-80): a worker Body's liveness
carrier is ticked where a tick is due, an assistant seat's goal claims are renewed, and any other session gets nothing. This
module answers only calls on which that does nothing: it reads, writes nothing and starts nothing. A call with a tick due is the
child's, which starts it, as the injector's answerer leaves a due heartbeat (a detached start does not belong on the
dispatcher's two seconds, and a stamp whose start never happened would hold the next one back).

WHICH CALLS. A payload whose first key is a plain session id (the sid shape of _hook_payload.sh), from a dispatcher whose
environment names no agent, session or path (HOOK_PATHS_FROM_FILES, as for _context_reads_fast.py), a session with exactly one
flat binding that is no assistant seat, a PreToolUse call with a tool_name, and no tick due (_bash_inject_fast._tick_due, the
injector's reading of maybe_tick's decision). Anything else is a decline, and the child runs and decides.

NOT AFTER THE CALL. Then the child also writes a presence record, whose goal_id it reads from the agent's team-state row
(_executing_goal, which parses YAML). The dispatcher runs with -S and has no yaml, so it cannot give the record its goal, and a
second reader of that file would be a second reader of its format. The PostToolUse call stays the child's.

THE COMPARED CALL. The child prints nothing, exits 0 and starts no tick. A tick stamp that moved is a mismatch, and so is one
that appeared where there was none, unless the stamp was not yet due when this was asked and fell due before the child
ticked. A seat stamp written since is one too: an assistant seat is never answered.
"""
import os
import re
import time

# hook_dispatch.py (PATH_ENV_NAMES) sets this for its children when nothing in ITS environment names an agent, a session or a path.
PATHS_FROM_FILES = "HOOK_PATHS_FROM_FILES"
_WS = rb"[ \t\r\n]*"
_RE_SID = re.compile(_WS + rb"\{" + _WS + rb'"session_id"' + _WS + b":" + _WS + rb'"([0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12})"')


def _session(payload):
    """The session id hook_payload_try sid serves from this payload, where it is a plain one; else None."""
    if not isinstance(payload, bytes) or b"\x00" in payload or not (payload.endswith(b"}") or payload.endswith(b"}\n")):
        return None
    found = _RE_SID.match(payload[:4096])
    return found.group(1).decode("ascii") if found else None


def _event(payload):
    """The hook_event_name the payload carries, or None where it is not a plain string. The child reads the event out of the
    payload (hook_event_name == "PreToolUse" ticks a start, otherwise it is a PostToolUse default), so the two names are the
    child's: anything else leaves the call to it."""
    found = re.search(rb'"hook_event_name"' + _WS + b":" + _WS + rb'"([A-Za-z]+)"', payload[:4096])
    if found is None:
        return None
    return found.group(1).decode("ascii")


def _tool(payload):
    """The tool_name the payload carries, or None where it is not a plain string. The child reads payload.get("tool_name","")
    and leaves the call on an empty one; a tool_name that is not a string it can write is left to it."""
    found = re.search(rb'"tool_name"' + _WS + b":" + _WS + rb'"((?:\\\\|[^"\\])*)"', payload[:4096])
    if found is None:
        return None
    raw = found.group(1)
    if b"\\" in raw:                       # a doubled backslash is the only escape the capture admits; one is decoded, none is left
        raw = raw.replace(b"\\\\", b"\\")
        if b"\\" in raw:
            return None
    return raw.decode("ascii") if raw else ""


def _agent(fast, project_dir, sid):
    """(agent folder, mode, binding text) of the one flat binding of this session that session-binding-read.sh reads in bash,
    else None. The same resolver _retrieval_pulse_fast.py uses: one binding, the flat one, the agent name and session id
    agreeing."""
    agents = os.path.join(project_dir, fast._AGENTS_PARENT_DIR)
    found = None
    for entry in os.scandir(agents):
        if not entry.is_dir() or not fast._valid_agent_name(entry.name):
            continue
        if fast._isreg(os.path.join(agents, entry.name, fast._SESSIONS_DIRNAME, sid, "binding.yaml")):
            if found is not None:
                return None               # two bindings for one session: the resolver picks and logs the shadow
            found = entry.name
    if found is None or not (found[0] in fast._LOWER and fast._NAME_CHARS.issuperset(found)):
        return None
    folder = os.path.join(agents, found)
    if not fast._isreg(os.path.join(folder, "local-paths.conf")):
        return None
    with open(os.path.join(folder, fast._SESSIONS_DIRNAME, sid, "binding.yaml"), "rb") as fh:
        raw = fh.read(4097)
    if len(raw) > 4096:
        return None
    try:       # the line that names the agent must be this name, and one YAML reads as a boolean or null is refused there
        text = raw.decode("utf-8")
        mode = fast._flat_binding(text, sid, found)
    except (fast._Fall, UnicodeDecodeError):
        return None
    return folder, mode, text


def tick(payload, project_dir, env):
    if env.get(PATHS_FROM_FILES) != "1" or env.get("MIND_AGENT"):
        return None
    sid = _session(payload)
    if sid is None or _event(payload) != "PreToolUse":
        return None                   # after a call the child also writes the record (see above)
    if not _tool(payload):
        return None                   # the child leaves the call on an empty tool_name
    try:
        import _bash_inject_fast as fast

        if fast._esc is None:         # a python built without the C modules it stands on
            return None
        found = _agent(fast, project_dir, sid)
        if found is None:
            return None
        folder, mode, text = found
        if mode == "assistant":
            return None               # an assistant seat renews its goal claims here, which only the child does
        wm = folder + "/" + fast._SESSIONS_DIRNAME + "/" + sid + "/working-memory.yaml"
        landed = fast._isreg(wm) and fast._landed_mode(text) is not None
        began = time.time()
        due, since = fast._tick_due(folder, sid, landed, project_dir, env)
        if due:
            return None               # the child starts it
    except Exception:  # noqa: BLE001 -- whatever cannot be read plainly is the child's
        return None

    def unlike(child):
        try:
            if os.stat(project_dir + "/core/logs/heartbeat-hook/seat-" + sid).st_mtime > began - 0.05:
                return "tick"
        except OSError:
            pass
        try:
            ticked = os.stat(fast._tick_stamp(folder, sid, project_dir)).st_mtime
        except OSError:
            return ""
        if since is None:
            return "tick" if ticked > began - 0.05 else ""
        fell_due = began - since < fast.SHARED_HEARTBEAT_INTERVAL_S <= ticked - since
        return "tick" if ticked > since and not fell_due else ""

    return b"", None, unlike
