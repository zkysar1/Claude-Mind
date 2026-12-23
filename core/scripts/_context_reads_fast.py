#!/usr/bin/env python3
# IRREDUCIBLY LOCAL -- per-tool-call hook hot path: the dispatcher imports this under python -S. Standard library only;
# never import _paths here (it needs yaml and writes a warning when no agent is bound), never add a remote hop.
"""The two Read hooks, answered in the dispatcher's own process (hook_inprocess.py; ).

context-reads-gate.sh (PreToolUse) and context-reads-record.sh (PostToolUse) each start bash and, for most calls, python. This
module says what those children would say for the calls where that can be shown, and declines every other call.

WHICH CALLS. Only a payload the launchers read in bash: served() is the reader of _hook_payload.sh (shape partial_sid_fp),
written again here. For any other payload the launchers start an interpreter to decode it, and this module declines.
  gate    answers where the launcher leaves before it loads anything: an empty path, a ranged read, a path its scope hint turns
          away. Every other read is left to the child, so a refusal (exit 2) and the deleted-path advisory are always its own.
  record  answers when it knows the scope the child's context-reads.py would build: from the memo that script leaves (keep()),
          while everything the memo was worked out from is still as it was. It then makes the same engine call the child makes.

THE SCOPE MEMO. core/logs/context-reads-scope/<session id>, one line of JSON, written by context-reads.py when the dispatcher
started its launcher with PATHS_FROM_FILES set: the five arguments of the Scope it built, the session's folder, and what it saw
at every place that scope was worked out from (WATCHED: a folder's names, a file's bytes, or nothing there). The reader looks
at each of those places again and declines unless all are as they were. It holds no rule of its own about where an agent, a
binding or a world path lives: the list is the writer's, which has _paths. A memo is also declined once it is older than TTL_S,
which bounds whatever the list does not show (a link in one of the scope's paths that is pointed elsewhere, a write root that
is removed).

A start works its scope out first and looks at the places afterwards, so a place changed between the two would leave an old scope
beside the new look. One start cannot see that; two can. A memo is CONFIRMED, and only then served, when the memo it replaces was
left RENEW_S or longer before by a start that built the same scope from places that read the same: no hook lives that long, so
one change cannot fall into that gap of both starts.
"""
import json
import os
import re
import time
import zlib

MEMO_DIR = ("core", "logs", "context-reads-scope")
MEMO_V = 1
TTL_S = 900
RENEW_S = 60          # the writer leaves a memo younger than this as it is, and holds its own against an older one (keep())
RELOOK_S = 0.05       # the pause before the second look at a tracker that did not read as expected
# The dispatcher sets this for its children when nothing in ITS environment names an agent, a session or a path
# (hook_dispatch.py, PATH_ENV_NAMES). A memo is written and read only then, so one session id is never answered from a scope
# that another environment gave it.
PATHS_FROM_FILES = "HOOK_PATHS_FROM_FILES"

# --- the payload reader of _hook_payload.sh, byte for byte (C locale there, bytes here) ---------------------------------------
_WS = rb"[ \t\r\n]*"
_SCALAR = rb'("(?:\\\\|[^"\\])*"|-?[0-9]+(\.[0-9]+)?([eE][+-]?[0-9]+)?|true|false|null)'
_KEY = rb'"[A-Za-z_][A-Za-z0-9_]*"'
_KV = _KEY + _WS + b":" + _WS + _SCALAR
_OBJ = rb"\{" + _WS + b"(" + _KV + b"(" + _WS + b"," + _WS + _KV + b")*)?" + _WS + rb"\}"
_PAIR = _WS + b"," + _WS + _KEY + _WS + b":" + _WS + b"(" + _SCALAR + b"|" + _OBJ + b")"
_PAIR_S = _WS + b"," + _WS + _KEY + _WS + b":" + _WS + _SCALAR
_STRING = rb'"((?:\\\\|[^"\\])*)"'
_RE_SID = re.compile(_WS + rb"\{" + _WS + rb'"session_id"' + _WS + b":" + _WS + _STRING)
_RE_PRE = re.compile(_WS + rb"\{" + _WS + rb'"session_id"' + _WS + b":" + _WS + rb'"[^"\\]*"(' + _PAIR + b")*" + _WS + b"," + _WS + rb"\Z")
_RE_POST = re.compile(_WS + b":" + _WS + rb"\{" + _WS + rb'"file_path"' + _WS + b":" + _WS + _STRING)
_RE_TAIL = re.compile(b"(" + _PAIR_S + b")*" + _WS + rb"\}")
_RE_PART = re.compile(rb'"(offset|limit|pages)"' + _WS + b":" + _WS + rb"[^n \t\r\n]")
_PRINTABLE = re.compile(rb"[\x20-\x7e]*\Z")
_HEX = frozenset("0123456789abcdefABCDEF")
# _in_scope_hint of the gate launcher: its words, then what marks a name that is not written plainly
_HINT = ("core/config", ".claude/skills", "knowledge/tree", "conventions", "aspirations-compact", "//", "./", " /", "~")
_DRIVE = re.compile(r"[A-Za-z]:[\\/]")


def served(raw):
    """(ranged, session id, file path) as hook_payload_try partial_sid_fp serves them, or None where it does not serve."""
    if not isinstance(raw, bytes) or not raw or b"\x00" in raw:      # bash drops a NUL from what it reads; no host writes one
        return None
    if not (raw.endswith(b"}") or raw.endswith(b"}\n")):
        return None
    head = raw[:4096]
    found = _RE_SID.match(head)
    if found is None:
        return None
    sid = found.group(1)                  # no backslash to undo, no byte to refuse: _RE_PRE and the look at pre see to both
    if b"|" in sid:
        return None
    at = head.find(b'"tool_input"')
    if at < 0:
        return None
    pre, post = head[:at], head[at + 12:]
    if _PRINTABLE.match(pre) is None or _RE_PRE.match(pre) is None:
        return None
    found = _RE_POST.match(post)
    if found is None:
        return None
    path = found.group(1).replace(b"\\\\", b"\\")
    if _PRINTABLE.match(path) is None:
        return None
    tail = _RE_TAIL.match(post[found.end():])
    if tail is None:
        return None
    return _RE_PART.search(tail.group(0)) is not None, sid.decode("ascii"), path.decode("ascii")


# --- the gate ------------------------------------------------------------------------------------------------------------------

def _hinted(path):
    """_in_scope_hint of the gate launcher, line for line: True where the launcher goes on to context-reads.py. Only an absolute
    path with no colon past its drive is judged by its words, in lower case; `served` lets through nothing but printable ASCII, so
    lower() is bash's own."""
    plain = path.replace("\\", "/")
    if ":" in plain[2:] or not (plain.startswith("/") or plain[1:3] == ":/"):
        return True
    low = plain.lower()
    return any(part in low for part in _HINT)


def gate(payload, project_dir, env):
    call = served(payload)
    if call is None:
        return None
    ranged, _sid, path = call
    if path and not ranged and _hinted(path):
        return None                       # a read the child may refuse or advise on: its own to answer
    folder = os.path.join(project_dir, "core", "logs", "hook-fires")
    sentinel = os.path.join(folder, "context-reads-gate")
    asked = time.time()

    def commit():                         # the launcher's first line: the file hook-fire-audit reads the last fire from
        if env.get("PYTEST_CURRENT_TEST"):
            return                        # which a test run leaves alone, as that line does ()
        try:
            os.makedirs(folder, exist_ok=True)
            open(sentinel, "wb").close()
        except OSError:                   # the launcher goes on without that file as well
            pass

    def unlike(_child=None):              # the child fires after this call was asked about: its file is no older than that
        try:
            seen = os.stat(sentinel)
        except OSError:
            return "sentinel(missing)"
        if seen.st_size:
            return "sentinel(size:%d)" % seen.st_size
        return "" if seen.st_mtime >= asked - 2 else "sentinel(old:%ds)" % (asked - seen.st_mtime)

    return b"", commit, unlike


# --- the scope memo ------------------------------------------------------------------------------------------------------------

def _seen(path):
    """What a watched place holds now: [kind, length, checksum] of a folder's names or a file's bytes, or ["-", 0, 0] where nothing
    can be read. Bytes, not times: a file changed in place to the same size at the same time still reads as changed (guard-1750)."""
    try:
        if os.path.isdir(path):
            kind, blob = "d", "\n".join(sorted(os.listdir(path))).encode("utf-8", "surrogateescape")
        else:
            with open(path, "rb") as fh:
                kind, blob = "f", fh.read()
    except OSError:
        return ["-", 0, 0]
    return [kind, len(blob), zlib.crc32(blob)]


def _rewrite(path, body):
    """Leave body in the file without the file being empty, or holding a piece of what it held, on the way (rb-102949, rb-103007):
    calls of one session run side by side, and a reader or a second writer in that gap would find no memo. One write of body,
    filled with line ends up to the length the file had, then the cut to the length of body."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o644)
    try:
        os.write(fd, body + b"\n" * (os.fstat(fd).st_size - len(body)))
        os.ftruncate(fd, len(body))
    finally:
        os.close(fd)


def _body(memo):
    """The line a memo is kept as: its parts, and a checksum of them. Starts that write at once can leave a file that mixes their
    lines and still reads as JSON; the checksum tells such a file from a line a start wrote."""
    parts = json.dumps(memo, sort_keys=True, separators=(",", ":"))
    return ('{"memo":%s,"sum":%d}\n' % (parts, zlib.crc32(parts.encode("utf-8")))).encode("utf-8")


def _held(path, now):
    """(the memo in the file, how many seconds ago it was left), or (None, 0.0) where no whole line of a start can be read."""
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
            written = os.fstat(fh.fileno()).st_mtime
        memo = json.loads(raw.decode("utf-8"))["memo"]
        if not isinstance(memo, dict) or _body(memo) != raw.rstrip(b"\n") + b"\n":
            return None, 0.0
    except (OSError, ValueError, KeyError, TypeError):
        return None, 0.0
    return memo, (time.time() if now is None else now) - written


def _young(was, age):
    return was is not None and -2 <= age < RENEW_S


def keep(project_root, sid, scope, session_dir, watch, now=None):
    """The writer (context-reads.py): leave this session's memo. scope is the five Scope arguments as strings (None where there is
    none, a list for the write roots); watch is every place the scope was worked out from. A memo under RENEW_S old is left as it
    is, whatever this start built: an older one is what this start is held against. The new memo is confirmed when that older one
    says the same in every part."""
    if not _is_uuid(sid):                 # the session id names the file, so nothing else may be one
        return
    folder = os.path.join(project_root, *MEMO_DIR)
    was, age = _held(os.path.join(folder, sid), now)
    if _young(was, age):
        return
    memo = {"v": MEMO_V, "sid": sid, "scope": scope, "session_dir": session_dir, "watched": [[p] + _seen(p) for p in watch]}
    same = was is not None and all(was.get(part) == said for part, said in memo.items())
    memo["confirmed"] = same and age >= RENEW_S
    os.makedirs(folder, exist_ok=True)
    _rewrite(os.path.join(folder, sid), _body(memo))


def young(project_root, sid, now=None):
    """The writer's question before it does the work of a new memo: would keep() leave the one on disk as it is? The same
    answer keep() gives itself, so asking first saves work and changes no file."""
    return _young(*_held(os.path.join(project_root, *MEMO_DIR, sid), now))


def load(project_dir, sid, env, now=None):
    """The reader: this session's memo while it can be trusted, else None."""
    if env.get(PATHS_FROM_FILES) != "1":
        return None
    memo, age = _held(os.path.join(project_dir, *MEMO_DIR, sid), now)
    if memo is None or not -2 <= age <= TTL_S:
        return None
    try:
        scope, watched = memo["scope"], memo["watched"]
        if memo["v"] != MEMO_V or memo["sid"] != sid or memo["confirmed"] is not True or not isinstance(memo["session_dir"], str):
            return None
        if not isinstance(scope["project_root"], str) or not isinstance(scope["agent_dir"], str) or not scope["agent_name"]:
            return None
        if not isinstance(scope["agent_write_roots"], list) or not (scope["world_dir"] is None or isinstance(scope["world_dir"], str)):
            return None
        if not os.path.isdir(memo["session_dir"]):        # else the tracker is the agent-wide file, which the engine may clear
            return None
        if scope["world_dir"] is not None and not os.path.isdir(scope["world_dir"]):      # a world that is gone: the child's to show
            return None
        for place, kind, length, checksum in watched:
            if _seen(place) != [kind, length, checksum]:
                return None
    except (KeyError, TypeError, ValueError):
        return None
    return memo


def _scope(engine, memo):
    said = memo["scope"]
    return engine.Scope(engine.Path(said["project_root"]),
                        engine.Path(said["world_dir"]) if said["world_dir"] else None,
                        engine.Path(said["agent_dir"]), said["agent_name"], tuple(said["agent_write_roots"]))


# --- the recorder --------------------------------------------------------------------------------------------------------------

def _is_uuid(sid):
    return len(sid) == 36 and all(sid[i] == "-" for i in (8, 13, 18, 23)) and _HEX.issuperset(sid.replace("-", "")) and sid.count("-") == 4


def record(payload, project_dir, env):
    call = served(payload)
    if call is None:
        return None
    ranged, sid, path = call
    if not path:
        return b"", None, None            # the launcher leaves: nothing to record
    absolute = _DRIVE.match(path) is not None if os.name == "nt" else path.startswith("/")
    if not absolute or not _is_uuid(sid):
        return None
    memo = load(project_dir, sid, env)
    if memo is None:
        return None

    def commit():
        import context_reads as engine
        engine.run_record(_scope(engine, memo), path, session_id=sid, partial=ranged)

    def look():
        import context_reads as engine
        scope = _scope(engine, memo)
        normalized = engine.normalize_path(path)
        header, full, part = engine.peek_tracker(scope, sid)
        if not engine.is_in_scope_record(scope, normalized):
            wrong = "has-unexpected" if normalized in full or normalized in part else ""
        elif header is None and not full and not part:
            wrong = "missing"
        elif header != sid:
            wrong = "header"
        elif ranged:
            wrong = "" if normalized in full or normalized in part else "lacks-partial"
        else:                             # a ranged entry may stand beside the whole one: a ranged read of the same file in the
            wrong = "" if normalized in full else "lacks-full"        # same message can fall between the two steps of this record
        return "tracker(%s,%s)" % (wrong, sid[:8]) if wrong else ""

    def unlike(_child=None):
        """What the tracker holds that a record of this call would not have left, or "". The calls of one message write the same
        tracker side by side, and a look that falls into another call's write can read a line short. So a tracker that does not
        read as expected is looked at once more after RELOOK_S, and that second look is the one reported."""
        if not look():
            return ""
        time.sleep(RELOOK_S)
        return look()

    return b"", commit, unlike
