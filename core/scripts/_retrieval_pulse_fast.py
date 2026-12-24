#!/usr/bin/env python3
# IRREDUCIBLY LOCAL -- per-tool-call hook hot path: the dispatcher imports this under python -S. Standard library only;
# never import _paths here (it needs yaml and writes a warning when no agent is bound), never add a remote hop.
"""The zero-retrieval pulse hook, answered in the dispatcher's own process for the call that says nothing (hook_inprocess.py; ).

retrieval-pulse-hook.sh runs after every tool call of every tool, and almost every call is a silent tick: it adds one to a counter file
beside the session's tracker and prints nothing. This module says what that tick would leave and print, for the calls where that can be
shown, and declines every other call. The rules of the count are the engine's (context_reads.retrieval_pulse_step), written once.

WHICH CALLS. A payload whose first key is a plain session id (the sid shape of _hook_payload.sh), from a dispatcher whose environment
names no agent, session or path (HOOK_PATHS_FROM_FILES, as for _context_reads_fast.py), and a session with exactly one binding, the flat
one session-binding-read.sh reads in bash. Past that, the launcher's own steps in its order:
  - the held-goal news (once in NEWS_EVERY_S, for a session that holds a goal): a call it is due on, or may fall due on before the
    launcher looks at the clock, is the child's, because the child then writes the stamp and starts an interpreter;
  - a loop session (agent-mode says autonomous) with no news due: the launcher leaves at once. Answered, nothing to leave on disk;
  - any other session: the tick. Answered while it is silent. A tick that FIRES is the child's: it also writes to stderr and to the
    gate log.

THE COMPARED CALL. Calls of one session run side by side and each one rewrites the counter, so the child of a call that was worked out
here reads it after any number of other ticks, and one of them, its own too, may be the one that fires. No figure bounds how many: one
message can start twenty calls. So ``unlike`` allows for nothing by number and says only what can be shown. The counter reads exactly
what this tick would have left: a match. Nobody has written it since, or it holds a count that no recorded retrieval explains, or the
child said what no tick of this pulse says: a mismatch. Anything else is what the calls beside it leave, and proves nothing either way.
One thing a child says is no tick's: the held-goal news, when it fell due after the answer was worked out (the launcher reads the clock
later, on a loaded box by more than the guard) or a goal was claimed in between. Answered, that news goes out on the next call, so the
pair proves nothing; told by a child on time, it is a mismatch.
"""
import os
import re
import time

# hook_dispatch.py (PATH_ENV_NAMES) sets this for its children when nothing in ITS environment names an agent, a session or a path.
PATHS_FROM_FILES = "HOOK_PATHS_FROM_FILES"
# NEWS_EVERY_S of retrieval-pulse-hook.sh: the two change together (a test reads the launcher's figure).
NEWS_EVERY_S = 120
NEWS_GUARD_S = 3       # the launcher reads the clock after this answer was worked out, and must not find the news due when this did not
RELOOK_S = 0.05        # the counter is replaced under its name: a look at that instant can fail on Windows, and is taken once more
NEWS_MARK = b"[held-goal-news]"       # what every note of held_goal_news.py starts with

_WS = rb"[ \t\r\n]*"
_RE_SID = re.compile(_WS + rb"\{" + _WS + rb'"session_id"' + _WS + b":" + _WS + rb'"([0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12})"')
_RE_STAMP = re.compile(rb"[1-9][0-9]{0,11}")      # no leading zero (bash reads one as octal), and short of the 64 bits bash counts in


def _session(payload):
    """The session id hook_payload_try sid serves from this payload, where it is a plain one; else None."""
    if not isinstance(payload, bytes) or b"\x00" in payload or not (payload.endswith(b"}") or payload.endswith(b"}\n")):
        return None
    found = _RE_SID.match(payload[:4096])
    return found.group(1).decode("ascii") if found else None


def _agent(fast, project_dir, sid):
    """(agent name, its folder) of the one flat binding of this session that session-binding-read.sh reads in bash, else None."""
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


def _scope(engine, project_dir, folder, name):
    """The scope the child's context-reads.py builds for this agent, as far as the pulse reads it: the tracker and the counter beside it
    lie under the agent's folder and its sessions (write roots and a world are read by no other subcommand)."""
    return engine.Scope(engine.Path(project_dir), None, engine.Path(folder), name, ())


def _loop(fast, folder):
    """Whether agent-mode holds "autonomous" once every space, tab, CR and LF is removed (the launcher's tr -d); None past 4096 bytes."""
    try:
        with open(os.path.join(folder, fast._SESSION_DIRNAME, "agent-mode"), "rb") as fh:
            raw = fh.read(4097)
    except OSError:
        return False
    return None if len(raw) > 4096 else raw.translate(None, b" \t\r\n") == b"autonomous"


def _news_may_be_due(fast, session_dir, now):
    """False only where the launcher leaves the news alone on this call and writes nothing for it."""
    if not fast._isreg(os.path.join(session_dir, "body-claims")):
        return False
    try:
        with open(os.path.join(session_dir, "held-goal-news.stamp"), "rb") as fh:
            raw = fh.read(256)
    except OSError:
        return True                       # no stamp, or none that can be read: last = 0, due
    if len(raw) == 256 and b"\n" not in raw:
        return True                       # a first line longer than what was read
    line = raw.split(b"\n", 1)[0].strip(b" \t")      # read -r: the line, with the space and tab around it dropped, a CR kept
    if _RE_STAMP.fullmatch(line) is None:
        return True
    return now - int(line) >= NEWS_EVERY_S - NEWS_GUARD_S


def _news_stamp(session_dir):
    """The time in the held-goal news stamp, or None where it holds no plain number."""
    try:
        with open(os.path.join(session_dir, "held-goal-news.stamp"), "rb") as fh:
            line = fh.read(64).split(b"\n", 1)[0].strip(b" \t")
    except OSError:
        return None
    return int(line) if _RE_STAMP.fullmatch(line) else None


def _told_late(child, session_dir, answered_at, claimed, last):
    """True where the child told a held-goal news this answer could not have known of: nothing was claimed when it was worked out and
    a claim was written since, or no news was due then (``last``, the news stamp as it stood) and the child's own stamp shows it read
    the clock past the guard."""
    if child.code != 0 or child.stderr.strip() or NEWS_MARK not in child.stdout:
        return False
    if not claimed:
        try:
            return os.stat(os.path.join(session_dir, "body-claims")).st_mtime >= answered_at
        except OSError:
            return False
    told = _news_stamp(session_dir)
    return last is not None and answered_at - last < NEWS_EVERY_S and told is not None and told - answered_at > NEWS_GUARD_S


def _stamp(path):
    """When the counter was last written, or None where there is none."""
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return None


def _held(path):
    """The (count, streak) in the counter, or None where it holds no two numbers."""
    try:
        count, streak = path.read_text(encoding="utf-8").split()
        return int(count), int(streak)
    except (OSError, ValueError):
        return None


def pulse(payload, project_dir, env):
    if env.get(PATHS_FROM_FILES) != "1" or env.get("MIND_AGENT"):
        return None
    sid = _session(payload)
    if sid is None:
        return None
    try:
        import _bash_inject_fast as fast

        if fast._esc is None:             # a python built without the C modules it stands on
            return None
        found = _agent(fast, project_dir, sid)
        if found is None:
            return None
        name, folder = found
        session_dir, now = os.path.join(folder, fast._SESSIONS_DIRNAME, sid), int(time.time())
        if _news_may_be_due(fast, session_dir, now):
            return None
        claimed = fast._isreg(os.path.join(session_dir, "body-claims"))
        last = _news_stamp(session_dir) if claimed else None       # read apart from the due check: a late news is judged by it

        def late_news(child):
            return None if _told_late(child, session_dir, now, claimed, last) else ""

        loop = _loop(fast, folder)
        if loop is None:
            return None
        if loop:
            return b"", None, late_news
        import context_reads as engine

        scope = _scope(engine, project_dir, folder, name)
        threshold = engine.pulse_threshold(None, env)
        if threshold <= 0:                # the pulse is off: the launcher's python start ends at once, and writes nothing
            return b"", None, late_news
        result, path, state = engine.retrieval_pulse_step(scope, session_id=sid, quiet=True, environ=env)
        if result[0] == 0 or path is None or state is None:
            return None                   # a tick that fires, or has no place to keep its count: the child's
    except Exception:  # noqa: BLE001 -- whatever cannot be read plainly is the child's
        return None
    expected, seen = state, _stamp(path)

    def commit():
        engine._write_pulse_state(path, *expected)

    def unlike(child):
        """What the counter holds that this tick would not have left, "", or None where the calls beside it have moved it (see above)."""
        if _told_late(child, session_dir, now, claimed, last):
            return None
        said = child.stdout.strip() or child.stderr.strip()
        if child.code != 0 or (said and engine.PULSE_ADVISORY.format(n=threshold).split(".")[0].encode("utf-8") not in said):
            return ""                     # no tick of this pulse says that: what the two said parts, and that is the mismatch
        held = _held(path)
        if held is None:
            time.sleep(RELOOK_S)
            held = _held(path)
        if held is None:
            return "pulse state (expected %d:%d, found none)" % expected
        if _stamp(path) == seen:
            return "pulse state (expected %d:%d, not written)" % expected
        if held == expected and not said:
            return ""
        counts = expected[0], engine.count_deliberate_retrievals(scope, session_id=sid)
        if min(counts) <= held[0] <= max(counts):
            return None
        return "pulse state (expected %d:%d, found %d:%d)" % (expected + held)

    return b"", commit, unlike
