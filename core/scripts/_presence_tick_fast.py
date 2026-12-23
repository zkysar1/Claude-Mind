#!/usr/bin/env python3
# IRREDUCIBLY LOCAL -- per-tool-call hook hot path: the dispatcher imports this under python -S. Standard library only;
# never import _paths here (it needs yaml and writes a warning when no agent is bound), never add a remote hop.
"""The PostToolUse presence tick, answered in the dispatcher's own process (hook_inprocess.py; ).

presence-tick.sh runs after every tool call of every tool and, on a PostToolUse call, starts bash and then python to write one
record of that call to world/presence/<agent>.jsonl. This module says what that record would be and what the child would leave on
disk, for the calls where that can be shown, and declines every other call.

WHICH CALLS. A payload whose first key is a plain session id (the sid shape of _hook_payload.sh), from a dispatcher whose
environment names no agent, session or path (HOOK_PATHS_FROM_FILES, as for _context_reads_fast.py), a session with exactly one
binding, and a PostToolUse call. A PreToolUse call is the child's: it ticks a liveness carrier (a detached spawn), which this
answerer does not reproduce. The child's own early-outs are reproduced as declines -- an empty tool_name, a tool_name that is not a
plain string, or no agent to record under.

WHAT IS LEFT ON DISK. The record the child appends, and only the record. The child's locked_append_jsonl also takes a lock, writes
a history snapshot and a changelog row; those are left alone here, because the presence record is a visibility-only feed the child
rebuilds from the same rows and a snapshot of a file that is truncated at session-end is not evidence. A lock is not taken either:
the whole point of the answerer is to remove the per-call process cost, and the file is one agent's own, sync-excluded and truncated
at session-end, so a lock would buy the latency back. The commit writes the one line, the way LocalBackend.append_jsonl_record
writes it (ensure_ascii, LF).

THE COMPARED CALL. Calls of one session run side by side and each appends a record, so the child of a call that was worked out here
reads the presence file after any number of other records, and one of them, its own too, may be the one that is missing. No figure
bounds how many: one message can start twenty calls. So ``unlike`` allows for nothing by number and says only what can be shown.
The record reads exactly what this tick would have left: a match. Nobody has written it since, or the file holds a record that no
record of this call explains, or the child said what no record says: a mismatch. Anything else is what the calls beside it leave,
and proves nothing either way.
"""
import datetime
import os
import re
import time

# hook_dispatch.py (PATH_ENV_NAMES) sets this for its children when nothing in ITS environment names an agent, a session or a path.
PATHS_FROM_FILES = "HOOK_PATHS_FROM_FILES"
RELOOK_S = 0.05        # the presence file is replaced under its name by the child of a call beside this one: a look at that instant
                       # can fail, and is taken once more (the same pause _retrieval_pulse_fast.py takes on its counter)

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
    """(agent name, its folder) of the one flat binding of this session that session-binding-read.sh reads in bash, else None.
    The same resolver _retrieval_pulse_fast.py uses: one binding, the flat one, the agent name and session id agreeing."""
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
        fast._flat_binding(raw.decode("utf-8"), sid, found)
    except (fast._Fall, UnicodeDecodeError):
        return None
    return found, folder


def _world_dir(project_dir, folder):
    """The world folder the child's presence record lands under, or None where it cannot be shown. The child's _paths reads
    MIND_WORLD, then .mind-data/.env.local, then .mind-data/world, then the agent's local-paths.conf WORLD_PATH. The dispatcher
    environment names no MIND_WORLD (that is what PATHS_FROM_FILES means), so the first three are the ones that answer; a
    WORLD_PATH in the agent's conf is read and compared with the folder it was found under, and refused where it points elsewhere."""
    val = os.environ.get("MIND_WORLD")
    if val:
        return val
    mind = os.path.join(project_dir, ".mind-data")
    if os.path.isdir(mind):
        env_path = os.path.join(mind, ".env.local")
        if os.path.isfile(env_path):
            try:
                with open(env_path, "rb") as fh:
                    for line in fh.read(4096).splitlines():
                        key, eq, val2 = line.partition(b"=")
                        if key.strip() == b"WORLD_PATH" and val2.strip():
                            return val2.strip().decode("utf-8", errors="replace")
            except OSError:
                pass
        sub = os.path.join(mind, "world")
        if os.path.isdir(sub):
            return sub
    try:
        with open(os.path.join(folder, "local-paths.conf"), "rb") as fh:
            for line in fh.read(4096).splitlines():
                key, eq, val2 = line.partition(b"=")
                if key.strip() == b"WORLD_PATH" and val2.strip():
                    return val2.strip().decode("utf-8", errors="replace")
    except OSError:
        pass
    return None


def _seq(presence_dir, agent):
    """The monotonic seq the child's .seq-<agent> file would hold after this record, or None where it cannot be read or written.
    The child reads the file, adds one, writes it back, and never lets a failure stop the record (its seq defaults to 0)."""
    path = os.path.join(presence_dir, ".seq-" + agent)
    seq = 0
    try:
        with open(path, "rb") as fh:
            text = fh.read(64).decode("ascii").strip()
        if text:
            seq = int(text)
    except (OSError, ValueError):
        seq = 0
    return seq + 1


def _stamp(path):
    """When the presence file was last written, or None where there is none."""
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return None


def _tail(path):
    """The last line of the presence file, or None where it cannot be read. The child appends, so its record is the last line."""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            back = min(size, 4096)
            fh.seek(size - back)
            chunk = fh.read()
    except OSError:
        return None
    line = chunk.rsplit(b"\n", 2)[-2] if chunk.count(b"\n") >= 2 else chunk.strip(b"\n")
    return line or None


def tick(payload, project_dir, env):
    if env.get(PATHS_FROM_FILES) != "1" or env.get("MIND_AGENT"):
        return None
    sid = _session(payload)
    if sid is None:
        return None
    event = _event(payload)
    if event != "PostToolUse":
        return None                   # a PreToolUse call (or an unnamed event) ticks a carrier, which this does not reproduce
    tool = _tool(payload)
    if tool is None or tool == "":
        return None                   # the child leaves the call on an empty tool_name
    try:
        import _bash_inject_fast as fast

        if fast._esc is None:         # a python built without the C modules it stands on
            return None
        found = _agent(fast, project_dir, sid)
        if found is None:
            return None
        name, folder = found
        world = _world_dir(project_dir, folder)
        if world is None:
            return None
        presence_dir = os.path.join(world, "presence")
        target = os.path.join(presence_dir, name + ".jsonl")
        seq = _seq(presence_dir, name)
        record = {
            "ts": datetime.datetime.now().isoformat(timespec="seconds"),
            "agent": name,
            "tool": tool,
            "goal_id": "",
            "phase": "",
            "seq": seq,
            "session_id": sid,
        }
        line = (json_dumps(record) + "\n").encode("utf-8")
    except Exception:  # noqa: BLE001 -- whatever cannot be read plainly is the child's
        return None
    seen = _stamp(target)
    expected = (name, seq, tool, sid)

    def commit():
        # The child's locked_append_jsonl: lock, history, JSONL append, changelog, unlock. The presence record is a
        # visibility-only feed (presence/ is sync-excluded and truncated at session-end), so the history and changelog legs
        # are left alone; the record itself is written under the same lock the child takes, the way LocalBackend writes it.
        try:
            os.makedirs(presence_dir, exist_ok=True)
            with open(os.path.join(presence_dir, ".seq-" + name), "wb") as fh:
                fh.write(str(seq).encode("ascii"))
            with open(target, "ab") as fh:
                fh.write(line)
        except OSError:
            pass

    def unlike(child):
        """What the presence file holds that this record would not have left, "", or None where the calls beside it have moved
        it (see above). The child appends, so a file that does not read as expected is looked at once more after RELOOK_S."""
        said = child.stdout.strip() or child.stderr.strip()
        if child.code != 0 or said:
            return ""                     # no tick of this presence writes that: what the two said parts, and that is the mismatch
        held = _tail(target)
        if held is None:
            time.sleep(RELOOK_S)
            held = _tail(target)
        if held is None:
            return "presence (expected %s:%d, found none)" % (name, seq)
        if _stamp(target) == seen:
            return "presence (expected %s:%d, not written)" % (name, seq)
        try:
            got = json.loads(held.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return "presence (expected %s:%d, unreadable)" % (name, seq)
        if got.get("agent") != name or got.get("seq") != seq or got.get("tool") != tool or got.get("session_id") != sid:
            return "presence (expected %s:%d, found %s:%s)" % (name, seq, got.get("agent"), got.get("seq"))
        return ""

    return b"", commit, unlike


def json_dumps(obj):
    """The exact serialiser the child's LocalBackend.append_jsonl_record uses: ensure_ascii=True, no spaces. json is imported
    at call time (not module top) so a build without the C modules never reaches here -- tick() declines on fast._esc first."""
    import json
    return json.dumps(obj, ensure_ascii=True)