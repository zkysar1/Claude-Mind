#!/usr/bin/env python3
"""The common PreToolUse[Bash] call of bash-agent-inject, answered in one lean interpreter ( u13).

bash-agent-inject.sh sourced two scripts and then started an interpreter that imported yaml, json, re, pathlib, datetime and threading before
it read a file: 83.5 ms, 63.8 ms of it CPU, before EVERY Bash call, and the slowest hook the harness timed in its own transcript (plan section
19). This file is started with `python3 -S` and imports four C modules (_json, _sha1, select, time), so a call costs the interpreter's start
and a few dozen system calls.

It serves a call only when it can show that bash-agent-inject.py (unchanged, still the authority) would print the same bytes and leave the same
files: a uuid session id with exactly one binding.yaml of the flat shape session-binding-write.py writes, a command the F4 cruft gate cannot
refuse, no heartbeat tick due, no stop to announce. Every decision is made BEFORE the first write, so a call it does not serve has changed
nothing, and is handed over with its payload to `bash-agent-inject.sh --full` (the unchanged path). Anything unexpected is a hand-over, never a
guess: the equivalence rules are listed in tests/test_bash_agent_inject_fast_path.py, which runs both paths on one corpus.

Exit 0 means the call was served or handed over. Any other exit means nothing was served: the wrapper then runs the unchanged path itself.
That includes a syntax error or a missing C module here, which fail before stdin is read.

The hook dispatcher asks decide() itself, on every system, in its own process (hook_inprocess.py): there a call that is not one for this
module starts bash-agent-inject.sh as a child. Windows differs in two lines of decide(), the shim's folder and the argv limit.

The layout constants and the three limits below are hand-mirrored (importing _session_binding, _shared_tick or _bash_inflight would cost the
imports this file exists to avoid): the constants by check-agents-parent-dir-sync.py, the limits by the test.
"""
import os
import sys

try:
    import errno
    import time
    from _json import encode_basestring_ascii as _esc
    from _json import make_scanner as _make_scanner
    from _sha1 import sha1 as _sha1
    from select import select as _select
except Exception:   # a build without the C modules: main() exits 3 before it reads stdin, and the wrapper takes the unchanged path
    _esc = None

# Layout constants, hand-mirrored (CLAUDE.md "Agent-dir Resolution", core/config/conventions/agent-dir-resolution.md).
_AGENTS_PARENT_DIR = "agents"
_SESSIONS_DIRNAME = "sessions"
_SESSION_DIRNAME = "session"

GOAL_ID_MAX_AGE_SEC = 6 * 3600           # bash-agent-inject.py
SHARED_HEARTBEAT_INTERVAL_S = 600        # _shared_tick.py
INFLIGHT_DIRNAME = ".bash-inflight"      # _bash_inflight.py DIRNAME
INFLIGHT_SLACK_S = 60.0                  # _bash_inflight.py SLACK_S
ARGV_MAX_COMMAND = 7634                  # bash-agent-inject.py _ARGV_MAX_COMMAND: a longer command is refused on a Windows host

_FLAT_MAX_LINES = 16                     # session-binding-read.sh's bound on a binding.yaml it reads in bash
_SEP = " \t\n\r"                         # JSON whitespace
_LOWER = "abcdefghijklmnopqrstuvwxyz"
_ALPHA = frozenset(_LOWER + _LOWER.upper())
_ALNUM = frozenset(_LOWER + _LOWER.upper() + "0123456789")
_HEX = frozenset("0123456789abcdefABCDEF")
_KEY_CHARS = frozenset(_LOWER + "_")
_NAME_CHARS = frozenset(_LOWER + "0123456789_-")
_PLAIN_CHARS = frozenset(_ALNUM | set("._/@+-"))
_QUOTED_CHARS = frozenset(chr(c) for c in range(0x20, 0x7F) if c != 0x27)
_SAFE_ID = frozenset(_ALNUM | set("._-"))
_PATH_CLASS = frozenset(_ALNUM | set("_/.\\-"))   # the lookbehind of the F4 gate's patterns
_RESERVED_AGENTS = frozenset(("world", "meta", "core", "node_modules", "scripts"))
_YAML_WORDS = frozenset(("y", "n", "yes", "no", "true", "false", "on", "off", "null"))   # read as a boolean or null, not as text
_DIM = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)


class _Fall(Exception):
    """This call is not one the module serves: the unchanged hook decides it."""


class _Ctx:
    """What json.decoder.JSONDecoder hands the C scanner: json.loads is this scanner plus the whitespace rule in _loads."""
    strict = True
    object_hook = None
    object_pairs_hook = None
    parse_float = float
    parse_int = int
    parse_constant = {"-Infinity": float("-inf"), "Infinity": float("inf"), "NaN": float("nan")}.__getitem__
    memo = {}


def _loads(text):
    """json.loads(text), without importing json (8 ms of the interpreter's start: json.decoder pulls in re)."""
    n = len(text)
    i = 0
    while i < n and text[i] in _SEP:
        i += 1
    try:
        obj, end = _SCAN(text, i)
    except StopIteration:
        raise ValueError("expecting value")
    while end < n and text[end] in _SEP:
        end += 1
    if end != n:
        raise ValueError("extra data")
    return obj


_SCAN = _make_scanner(_Ctx) if _esc is not None else None


# ---------------------------------------------------------------------------------------------------------------------------------
# stdin
# ---------------------------------------------------------------------------------------------------------------------------------

def _read_stdin():
    """All of fd 0, bounded by HOOK_STDIN_TIMEOUT_S exactly as hook_helpers._read_stdin_bounded bounds it. A stdin that never reaches EOF
    gets the unchanged hook's answer (a log line, no stdout, exit 0) without a thread: select does what the thread's join did."""
    if os.isatty(0):
        sys.exit(0)
    try:
        bound = float(os.environ.get("HOOK_STDIN_TIMEOUT_S", "8"))
    except Exception:
        bound = 8.0
    deadline = time.monotonic() + bound
    chunks = []
    while True:
        left = deadline - time.monotonic()
        if left <= 0 or not _select([0], [], [], left)[0]:
            _stdin_timed_out(bound)
        chunk = os.read(0, 1 << 16)
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)


def _stdin_timed_out(bound):
    """hook_helpers._read_stdin_bounded's timeout branch: WARN on stderr, one line in core/logs/hook-stdin-timeouts.jsonl when core/logs
    exists, then the approve-with-no-mutation exit. The log line is the same one (same keys, same order, hook name as the unchanged
    hook's argv[0] basename gives it)."""
    try:
        os.write(2, ("WARN: hook stdin did not reach EOF within %.0fs -- approving with no mutation. The payload may have arrived in full "
                     "but the writer never closed the pipe (guard-664 class).\n" % bound).encode("utf-8"))
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        # HOOK_STDIN_TIMEOUT_LOG names another file, as in hook_helpers and _hook_stdin.sh ().
        log = os.environ.get("HOOK_STDIN_TIMEOUT_LOG") or root + "/core/logs/hook-stdin-timeouts.jsonl"
        if os.path.isdir(os.path.dirname(log)):
            def jstr(v):
                return "null" if v is None else _esc(v)
            line = ('{"ts": %s, "timeout_s": %s, "hook": %s, "sid": %s, "agent": %s, "reason": "stdin_no_eof_within_bound"}\n'
                    % (_esc(time.strftime("%Y-%m-%dT%H:%M:%S")), _jfloat(bound),
                       _esc(os.environ.get("CLAUDE_HOOK_NAME") or "bash-agent-inject.py"),
                       jstr(os.environ.get("MIND_SID")), jstr(os.environ.get("MIND_AGENT"))))
            _append(log, line)
    except Exception:
        pass
    sys.exit(0)


def _append(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o666)
    try:
        os.write(fd, text.encode("utf-8"))
    finally:
        os.close(fd)


# ---------------------------------------------------------------------------------------------------------------------------------
# small readers, each the same answer as the pathlib/json call the unchanged hook makes
# ---------------------------------------------------------------------------------------------------------------------------------

_IGNORED_ERRNOS = (errno.ENOENT, errno.ENOTDIR, errno.EBADF, errno.ELOOP) if _esc is not None else ()   # pathlib._ignore_error


def _stat(path):
    """os.stat(path), or None where Path.exists()/is_file()/is_dir() answer False. Any other OSError propagates, as it does there."""
    try:
        return os.stat(path)
    except OSError as e:
        if e.errno in _IGNORED_ERRNOS:
            return None
        raise
    except ValueError:
        return None


def _isreg(path):
    st = _stat(path)
    return st is not None and (st.st_mode & 0o170000) == 0o100000


def _isdir(path):
    st = _stat(path)
    return st is not None and (st.st_mode & 0o170000) == 0o040000


def _read_bytes(path, limit=None):
    with open(path, "rb") as f:
        return f.read() if limit is None else f.read(limit)


def _jfloat(x):
    """json.dumps for a float."""
    if x != x:
        return "NaN"
    if x == float("inf"):
        return "Infinity"
    if x == float("-inf"):
        return "-Infinity"
    return float.__repr__(x)


def _dump_value(v):
    """json.dumps for the three values bash-agent-inject copies through (description, timeout, run_in_background); anything else is a hand-over."""
    t = type(v)
    if t is str:
        return _esc(v)
    if t is bool:
        return "true" if v else "false"
    if t is int:
        return int.__repr__(v)
    if t is float:
        return _jfloat(v)
    if v is None:
        return "null"
    raise _Fall


# ---------------------------------------------------------------------------------------------------------------------------------
# the decisions
# ---------------------------------------------------------------------------------------------------------------------------------

def _is_uuid(sid):
    if len(sid) != 36 or sid[8] != "-" or sid[13] != "-" or sid[18] != "-" or sid[23] != "-":
        return False
    return _HEX.issuperset(sid[0:8] + sid[9:13] + sid[14:18] + sid[19:23] + sid[24:])


def _valid_agent_name(name):
    """_session_binding._valid_agent_name."""
    if not name or name in _RESERVED_AGENTS:
        return False
    for c in name:
        if c in "/\\ \t\n\r.":
            return False
    return True


def _flat_binding(text, sid, name):
    """The mode (or None) of a binding.yaml of the flat shape, whose session_id and agent lines agree with where it lies. Raises _Fall for any
    other shape. The lines are session-binding-read.sh's (`key:`, `key: plain`, `key: 'quoted'`, at most 16 lines, each key once), tightened
    where PyYAML could read a line differently from its text: a plain value other than the session id must start with a letter and not be a
    word YAML reads as a boolean or null (a date or a number would be built as one, and a date that is not one fails the whole parse), and a
    quoted value holds printable ASCII only."""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if len(lines) > _FLAT_MAX_LINES:
        raise _Fall
    seen = set()
    mode = None
    for line in lines:
        if not line:
            continue
        key, colon, rest = line.partition(":")
        if not colon or not key or not _KEY_CHARS.issuperset(key) or key in seen:
            raise _Fall
        seen.add(key)
        if rest == "":
            val = ""
        elif rest[0] != " ":
            raise _Fall
        else:
            v = rest[1:]
            if len(v) >= 2 and v[0] == "'" and v[-1] == "'":
                val = v[1:-1]
                if not _QUOTED_CHARS.issuperset(val):
                    raise _Fall
            elif v and v[0] in _ALNUM and _PLAIN_CHARS.issuperset(v):
                val = v
                if key != "session_id" and (v[0] not in _ALPHA or v.lower() in _YAML_WORDS):
                    raise _Fall
            else:
                raise _Fall
        if key == "session_id":
            if val != sid:
                raise _Fall
        elif key == "agent":
            if val != name:
                raise _Fall
        elif key == "mode":
            mode = val.strip() or None
    if "session_id" not in seen or "agent" not in seen:
        raise _Fall
    return mode


def _landed_mode(text):
    """_session_binding.landed_mode_in, past its is_file test: the first `mode:` line decides."""
    for line in text.splitlines():
        if line.startswith("mode:"):
            tokens = line[len("mode:"):].split()
            mode = tokens[0].strip("'\"") if tokens else ""
            return mode if (mode or "").strip() in ("reader", "assistant") else None
    return None


def _cruft_possible(command, names):
    """True when the F4 cruft gate (_detect_agent_dir_cruft) MIGHT refuse this command. It refuses only `mkdir ... NAME/session` and
    `> NAME/session` for an agent directory NAME that no path character precedes. This asks for less: a NAME/session, not followed by another
    word character, that no path character precedes, anywhere in the text. The quote stripping the gate does first can only remove text, so
    anything the gate matches is found here too; a command this flags goes to the unchanged hook, which applies the real gate."""
    n = len(command)
    i = command.find("/session")
    while i != -1:
        j = i + 8
        if j >= n or not (command[j].isalnum() or command[j] == "_"):
            for name in names:
                p = i - len(name)
                if p >= 0 and command.startswith(name, p) and (p == 0 or command[p - 1] not in _PATH_CLASS):
                    return True
        i = command.find("/session", i + 1)
    return False


def _text_of(v):
    """str(v or "").strip() for the two checkpoint fields; a value that is neither falsy nor a string is a hand-over."""
    if not v:
        return ""
    if type(v) is str:
        return v.strip()
    raise _Fall


def _days(y, m, d):
    """Days from 1970-01-01 to a proleptic Gregorian date."""
    y -= m <= 2
    era = y // 400
    yoe = y - era * 400
    doy = (153 * (m + (-3 if m > 2 else 9)) + 2) // 5 + d - 1
    doe = yoe * 365 + yoe // 4 - yoe // 100 + doy
    return era * 146097 + doe - 719468


def _age_s(sel):
    """(datetime.now() - datetime.strptime(sel, "%Y-%m-%dT%H:%M:%S")).total_seconds() for a stamp written with exactly that shape (ASCII
    digits, two-digit fields, a real date and time); strptime reads more shapes than this, and those are a hand-over. Both sides are naive local
    time, so a daylight saving change inside the interval counts as the wall clock shows it, as it does there; the two agree to the microsecond."""
    digits = sel[0:4] + sel[5:7] + sel[8:10] + sel[11:13] + sel[14:16] + sel[17:]
    if (len(sel) != 19 or sel[4] != "-" or sel[7] != "-" or sel[10] != "T" or sel[13] != ":" or sel[16] != ":"
            or not (digits.isascii() and digits.isdigit())):
        raise _Fall
    y, mo, d, h, mi, s = int(sel[0:4]), int(sel[5:7]), int(sel[8:10]), int(sel[11:13]), int(sel[14:16]), int(sel[17:19])
    leap = y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)
    if not (1 <= y and 1 <= mo <= 12 and 1 <= d <= (29 if mo == 2 and leap else _DIM[mo - 1]) and h <= 23 and mi <= 59 and s <= 59):
        raise _Fall
    t = time.time()
    lt = time.localtime(t)
    now_s = _days(lt.tm_year, lt.tm_mon, lt.tm_mday) * 86400 + lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec
    return (now_s - (_days(y, mo, d) * 86400 + h * 3600 + mi * 60 + s)) + (t - int(t))


def _goal_clause(ck_dir, own_sid=None):
    """The MIND_GOAL_ID clause the unchanged hook builds from the in-flight checkpoint: absent, unreadable or stale reads as no clause. own_sid is
    passed for the AGENT-WIDE file only (a session with no forked working memory): that file is shared by every such session, so it is this
    session's anchor only when it carries this session's id (g-115-13550); the per-session file is this Body's by its path."""
    try:
        ck = _loads(_read_bytes(ck_dir + "/iteration-checkpoint.json").decode("utf-8"))
        gid = _text_of(ck.get("goal_id"))
        sel = _text_of(ck.get("selected_at"))
        own = own_sid is None or _text_of(ck.get("session_id")) == own_sid
    except (OSError, ValueError, TypeError, AttributeError):
        return ""
    if own and gid and sel and 1 <= len(gid) <= 64 and _SAFE_ID.issuperset(gid):
        if _age_s(sel) <= GOAL_ID_MAX_AGE_SEC:
            return "export MIND_GOAL_ID=%s; " % gid
    return ""


def _tick_stamp(agent_dir, sid, root):
    """The file whose age _shared_tick.maybe_tick goes by: the agent's for the session that runs its loop, one of its own for any other."""
    state = agent_dir + "/" + _SESSION_DIRNAME
    running = ""
    try:
        running = _read_bytes(state + "/running-session-id").decode("utf-8").strip()
    except OSError:
        pass
    return state + "/claim-renewal-last" if running == sid else root + "/core/logs/heartbeat-hook/" + sid


def _tick_due(agent_dir, sid, landed, root, env):
    """_shared_tick.maybe_tick's decision for the Bash hook (full_allowed), and the time of the stamp it went by (None when it looked at none): True
    when it would spawn a tick, which this module does not do. maybe_tick swallows every exception, so every exception here is 'no tick'."""
    since = None
    try:
        state = agent_dir + "/" + _SESSION_DIRNAME
        if not _isreg(state + "/body-heartbeat-" + sid + ".json") or landed:
            return False, None
        if env.get("PYTEST_CURRENT_TEST") and not env.get("MIND_DIARY_SHARED_TICK_TEST"):
            return False, None
        stamp = _tick_stamp(agent_dir, sid, root)
        try:
            since = os.stat(stamp).st_mtime
            if time.time() - since < SHARED_HEARTBEAT_INTERVAL_S:
                return False, since
        except OSError:
            pass
        return True, since
    except Exception:
        return False, since


def _stop_pending(agent_dir, worker, mode):
    """True when _maybe_surface_stop might have something to say (a stop-requested file, for a session that owns the agent-level stop); the
    message and its stamp are the unchanged hook's to write. It swallows every exception, so every exception here is 'nothing to say'."""
    try:
        if worker or (mode or "").strip() in ("reader", "assistant"):
            return False
        return _isreg(agent_dir + "/" + _SESSION_DIRNAME + "/stop-requested")
    except Exception:
        return False


# ---------------------------------------------------------------------------------------------------------------------------------
# the effects (each fail-open, as in the unchanged hook)
# ---------------------------------------------------------------------------------------------------------------------------------

def _memo_word(path, memo, sid):
    """A memo that does not name the agent, as the anomaly log tells it: what it held (never its text), how many seconds before this read it
    was last written, and the first characters of the session. The row of one call then says which way of differing it met: a memo that was
    empty a moment after a write, one that is not there, one that cannot be opened, or one that holds something else."""
    try:
        if isinstance(memo, bytes):
            held = "other:%dB" % len(memo) if memo else "empty"
        elif isinstance(memo, FileNotFoundError):
            held = "missing"
        else:
            held = "unreadable:%s:%s" % (type(memo).__name__, getattr(memo, "errno", None))
        try:
            age = "%.2fs" % max(0.0, time.time() - os.stat(path).st_mtime)
        except OSError:
            age = "-"
        return "memo(%s,%s,%s)" % (held, age, sid[:8])
    except Exception:             # the file's name alone, never an error in its place
        return "memo"


def _write_memo(root, sid, agent):
    """_mark_binding_resolved: the agent this session resolved to, rewritten on every call. A memo that already names the agent is written over in
    place and never emptied on the way: calls of one session run side by side, and one that reads the memo empty has no agent to fall back on when
    its own binding read fails (g-378-18700). Only a memo that holds something else is emptied first."""
    try:
        d = root + "/core/logs/bash-inject-resolved"
        os.makedirs(d, exist_ok=True)
        data = agent.encode("utf-8")
        # Opened to read as well, and in binary: the read is what tells a memo that needs no emptying, and what it compares is what is on disk.
        fd = os.open(d + "/" + sid, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o666)
        try:
            # One byte more than the name is asked for, so that a longer memo that starts with the name is not taken for it.
            if os.read(fd, len(data) + 1) not in (b"", data):
                os.ftruncate(fd, 0)
            os.lseek(fd, 0, 0)
            os.write(fd, data)
        finally:
            os.close(fd)
    except Exception:
        pass


def _env_ms(name, default, env=None):
    try:
        return float((os.environ if env is None else env).get(name) or default)
    except ValueError:
        return default


def _timeout_s(timeout_ms, env=None):
    cap = _env_ms("BASH_MAX_TIMEOUT_MS", 600000, env)
    try:
        ms = float(timeout_ms)
    except (TypeError, ValueError):
        ms = _env_ms("BASH_DEFAULT_TIMEOUT_MS", 120000, env)
    return min(ms, cap) / 1000.0


def _read_window(path, env=None):
    """_bash_inflight._read: (start, expires) of one window; None when it is gone; a half-written one reads as just opened."""
    try:
        w = _loads(_read_bytes(path).decode("utf-8"))
        return float(w["start"]), float(w["expires"])
    except FileNotFoundError:
        return None
    except Exception:
        pass
    try:
        m = os.stat(path).st_mtime
    except Exception:
        return None
    return m, m + _env_ms("BASH_MAX_TIMEOUT_MS", 600000, env) / 1000.0 + INFLIGHT_SLACK_S


def _open_window(session_dir, command, timeout_ms, env=None):
    """_bash_inflight.open_window(session_dir, command_key(command), timeout_ms): this command is running from now, and this session's
    expired windows are dropped."""
    try:
        if not _isdir(session_dir):
            return
        d = session_dir + "/" + INFLIGHT_DIRNAME
        try:
            os.mkdir(d)
        except FileExistsError:
            if not _isdir(d):
                raise
        now = time.time()
        for name in os.listdir(d):
            w = _read_window(d + "/" + name, env)
            if w is not None and w[1] < now:
                try:
                    os.unlink(d + "/" + name)
                except FileNotFoundError:
                    pass
        key = _sha1(command.encode("utf-8", "surrogatepass")).hexdigest()[:20]
        body = '{"start": %s, "expires": %s}' % (_jfloat(now), _jfloat(now + _timeout_s(timeout_ms, env) + INFLIGHT_SLACK_S))
        # Written whole in one rename, never in place: a compare that reads this file while a second same-key call rewrites it ()
        # must see a complete window, not the half-emptied one O_TRUNC leaves between the truncate and the write.
        tmp = "%s/.tmp.%d.%d" % (d, os.getpid(), now)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o666)
        try:
            os.write(fd, body.encode("utf-8"))
        finally:
            os.close(fd)
        os.replace(tmp, d + "/" + key)
    except Exception:
        pass


# ---------------------------------------------------------------------------------------------------------------------------------
# the call
# ---------------------------------------------------------------------------------------------------------------------------------

def decide(data, script, env):
    """(stdout bytes, commit, unlike) for this payload, and nothing written yet. script names bash-agent-inject.py in the checkout the hook was started
    from, env is the environment it would run in. commit() leaves the two files the unchanged hook leaves (the resolved-agent memo and this command's
    in-flight window) and never raises. unlike() is for a caller that let the unchanged hook run all the same: it names what that run left on disk
    that commit() would not have left so, or ''. Raises _Fall, or anything else, for a call that is the unchanged hook's."""
    began = time.time()
    doc = _loads(data.decode("utf-8", "replace"))
    if type(doc) is not dict:
        raise _Fall
    tool_input = doc.get("tool_input") or {}
    if type(tool_input) is not dict:
        raise _Fall
    command = tool_input.get("command", "") or ""
    sid = doc.get("session_id", "") or ""
    if type(command) is not str or type(sid) is not str or not _is_uuid(sid):
        raise _Fall

    # SCRIPT_DIR and the project root, as bash-agent-inject.py derives them (Path(__file__).resolve().parent, twice up), and the shim's folder as
    # its prefix names it: on Windows in the /c/ form, the only one MSYS bash looks a program up in.
    if not _isreg(script):
        raise _Fall
    script_dir = os.path.dirname(os.path.realpath(script))
    shim_home = script_dir
    if os.name == "nt":
        script_dir = script_dir.replace("\\", "/")
        if script_dir[:1] not in _ALPHA or script_dir[1:3] != ":/":
            raise _Fall           # a network or a device path
        shim_home = "/" + script_dir[0].lower() + script_dir[2:]
        if not (_isreg(script_dir + "/.python-shim/python3") and _isreg(script_dir + "/.python-shim/python")):
            raise _Fall           # the prefix names a folder of two programs that _paths.sh makes, and the unchanged hook sources it
    elif sys.platform in ("cygwin", "msys") or not script_dir.startswith("/"):
        raise _Fall               # a python of MSYS has a Windows host's argv limit and other paths, and nothing here was measured on one
    root = os.path.dirname(os.path.dirname(script_dir))
    if not root or root.endswith("/"):
        raise _Fall               # a checkout at the top of a drive or of the file system
    agents = root + "/" + _AGENTS_PARENT_DIR

    # who this session is: exactly one binding.yaml for it among the agent dirs the resolver counts
    found = None
    names = []
    try:
        entries = list(os.scandir(agents))
    except OSError:
        raise _Fall
    for e in entries:
        name = e.name
        try:
            if not e.is_dir():
                continue
            if not name.startswith("."):
                names.append(name)
            if not _valid_agent_name(name):
                continue
            cand = agents + "/" + name + "/" + _SESSIONS_DIRNAME + "/" + sid + "/binding.yaml"
            if _isreg(cand):
                if found is not None:
                    raise _Fall           # two bindings for one session: the resolver picks and logs the shadow
                found = (name, cand)
        except OSError:
            raise _Fall
    if found is None:
        raise _Fall
    agent, cand = found
    if not (agent[0] in _LOWER and _NAME_CHARS.issuperset(agent)) or agent in _YAML_WORDS:
        raise _Fall
    if not _isreg(agents + "/" + agent + "/local-paths.conf"):
        raise _Fall
    raw = _read_bytes(cand, 4097)
    if len(raw) > 4096:
        raise _Fall
    text = raw.decode("utf-8")
    mode = _flat_binding(text, sid, agent)

    if _cruft_possible(command, names):
        raise _Fall

    # the role of this session: a forked working memory makes it a worker Body, unless its own /stop landed it
    agent_dir = agents + "/" + agent
    sdir = agent_dir + "/" + _SESSIONS_DIRNAME + "/" + sid
    wm = sdir + "/working-memory.yaml"
    forked = _stat(wm) is not None
    landed = forked and _isreg(wm) and _landed_mode(text) is not None
    worker = forked and not landed
    body_clause = ('export BODY_WM_PATH="%s"; export BODY_ROLE=worker; ' % wm) if worker else ""
    goal_clause = "" if landed else (_goal_clause(sdir) if worker else _goal_clause(agent_dir + "/" + _SESSION_DIRNAME, sid))
    # The checkpoint the clause was built from, so unlike() can tell whether a call beside this one moved it between the two reads
    # ( class 2): the clause is gone from the child's answer and the window is the sibling's, and the pair proves nothing.
    ck_path = (sdir if worker else agent_dir + "/" + _SESSION_DIRNAME) + "/iteration-checkpoint.json"
    # a subagent's call carries its parent's session id, and names the subagent beside it ()
    sub_id = doc.get("agent_id")
    sub_clause = ("export MIND_SUBAGENT_ID=%s; " % sub_id) if type(sub_id) is str and 1 <= len(sub_id) <= 64 and _SAFE_ID.issuperset(sub_id) else ""

    due, since = _tick_due(agent_dir, sid, landed, root, env)
    if due or _stop_pending(agent_dir, worker, mode):
        raise _Fall

    prefix = ('export PATH="%s/.python-shim:$PATH"; export MIND_AGENT=%s; %s%s%sexport MIND_SID=%s;'
              % (shim_home, agent, body_clause, goal_clause, sub_clause, sid))
    rest = command[len(prefix):] if command.startswith(prefix) else command
    if "MIND_SID=" in rest or "BODY_WM_PATH=" in rest:
        raise _Fall               # a pasted prefix may name another session: the full path decides ()
    if command.startswith(prefix):
        new_command, out = command, ""
    else:
        new_command = prefix + " " + command
        if os.name == "nt" and ((env.get("MIND_ARGV_CAP") or "").strip() or len(new_command.encode("utf-8", "replace")) > ARGV_MAX_COMMAND):
            raise _Fall           # the argv gate of a Windows host may refuse this command, in words of its own
        out = ('{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow", "updatedInput": {"command": %s'
               % _esc(new_command))
        for key in ("description", "timeout", "run_in_background"):
            if key in tool_input:
                out += ', "%s": %s' % (key, _dump_value(tool_input[key]))
        out += "}}}\n"

    def commit():
        _write_memo(root, sid, agent)
        _open_window(sdir, new_command, tool_input.get("timeout"), env)

    def unlike(_child=None):
        # Spelled out here once more, not shared with commit(): a path or a key that is wrong in one of the two then shows on the first call.
        off = []
        memo_path = root + "/core/logs/bash-inject-resolved/" + sid
        try:
            memo = _read_bytes(memo_path)
        except OSError as exc:
            memo = exc
        if memo != agent.encode("utf-8"):
            off.append(_memo_word(memo_path, memo, sid))
        window = _read_window("%s/%s/%s" % (sdir, INFLIGHT_DIRNAME, _sha1(new_command.encode("utf-8", "surrogatepass")).hexdigest()[:20]), env)
        lasts = _timeout_s(tool_input.get("timeout"), env) + INFLIGHT_SLACK_S
        if window is None or window[0] < began or abs(window[1] - window[0] - lasts) > 1:
            off.append("window")
        # The goal clause decide() built is gone or changed because a call beside this one moved the checkpoint ( class 2):
        # an iteration close removed it between the answerer's read and this one. Only when the clause was there to move.
        if goal_clause:
            try:
                if _goal_clause(os.path.dirname(ck_path)) == "":
                    off.append("checkpoint")
            except Exception:
                off.append("checkpoint")
        try:
            ticked = os.stat(_tick_stamp(agent_dir, sid, root)).st_mtime
        except Exception:         # no stamp, or a session id no tick goes by
            ticked = None
        # decide() said that no tick was due. One that became due while the unchanged hook ran comes a whole interval after the last.
        if ticked is not None and (0 < ticked - since < SHARED_HEARTBEAT_INTERVAL_S if since is not None else ticked > began - 0.05):
            off.append("tick")
        return " ".join(off)

    return out.encode("ascii"), commit, unlike


def _serve(data):
    """Decide the whole call, then write its effects and its answer. Raises _Fall (or anything else) only BEFORE the first write."""
    payload, commit, _ = decide(data, os.path.dirname(os.path.abspath(__file__)) + "/bash-agent-inject.py", os.environ)
    # ---- nothing above this line wrote anything ----
    commit()
    try:
        view = memoryview(payload)
        while view:
            view = view[os.write(1, view):]
    except Exception:
        pass


def _hand_over(data):
    """Run the unchanged path on this payload: stdin becomes a pipe holding it, and this process becomes `bash bash-agent-inject.sh --full`."""
    r, w = os.pipe()
    if len(data) <= 32768:                # well inside the pipe's 64 KiB: one write cannot block
        os.write(w, data)
        os.close(w)
    else:
        if os.fork() == 0:
            try:
                os.close(1)
                os.close(2)
                os.close(r)
                view = memoryview(data)
                while view:
                    view = view[os.write(w, view):]
            finally:
                os._exit(0)
        os.close(w)
    os.dup2(r, 0)
    os.close(r)
    wrapper = os.path.dirname(os.path.abspath(__file__)) + "/bash-agent-inject.sh"
    # allow-bare-bash: Linux only. The wrapper starts this file only when $OSTYPE is linux*, where PATH finds bash; guard-580 is the win32 System32 launcher.
    os.execvp("bash", ["bash", wrapper, "--full"])


def main():
    if _esc is None:
        sys.exit(3)
    data = _read_stdin()
    try:
        _serve(data)
    except Exception:
        _hand_over(data)


if __name__ == "__main__":
    main()
