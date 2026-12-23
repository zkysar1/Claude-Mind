"""POST /v1/hooks/eval — serve one hook call from the daemon (advisory hooks: ; gates: ).

The hook-tax plan (world/audit-reports/hook-tax-plan/plan.md, section 3 Stage 1
and section 7) replaces the interpreter + script launch of a recurring advisory
hook with one warm round trip to this endpoint. The client is the hook's own
local wrapper, never a dispatcher: it POSTs one envelope per hook call and, on
ANY answer other than 200 (refused connection, timeout, 4xx, 5xx), runs the
original hook body itself. That makes every refusal below safe: a request this
endpoint declines costs the caller the old path, never a lost or blocked hook.

REQUEST — a JSON object of at most MAX_ENVELOPE_BYTES; every key is required:
  v        envelope version, must be 1
  agent    agent name, and it MUST equal the X-Mind-Agent header
  sid      session id of the calling session
  cwd      absolute working directory of the calling session
  event    hook event name (PreToolUse, PostToolUse, ...)
  hook_id  which hook to evaluate
  payload  the hook's stdin JSON, verbatim (it carries tool_name / tool_input)
`payload` is the plan's "tool-input JSON": a bash wrapper cannot parse JSON, so
it splices the stdin it was handed into the envelope unchanged and the daemon
reads tool_name / tool_input out of it.

IDENTITY (plan A6, guard-2617). Identity comes from the envelope only. A missing
or partial envelope is rejected 400 and is never completed from the daemon's own
env or from "the first available agent". server.py resolves ctx.paths from the
X-Mind-Agent header, so that header must name the same agent: a missing header
would silently resolve to whichever agent sorts first.

RESPONSE 200 — the hook's observable behaviour, so the wrapper can replay it:
  {"ok": true, "hook_id", "event", "decision": "pass"|"deny",
   "exit_code", "stdout", "stderr"}
"deny" is exit 2 or a PreToolUse structured deny on stdout.
The silent pass is the common case. Its exact bytes are pinned by a test so a
bash wrapper can recognise it with a substring match and no JSON parser.

SERVED (hook_id, event) PAIRS are the keys of HOOKS. Anything else is 404
hook_not_served, which the wrapper treats as "run the original body".

A served pair may still DECLINE one call: its handler returns None and the answer is
409 needs_local_body. Same fall-through as a 404, scoped to one call instead of the
pair. A handler declines when answering would mean re-implementing the script's real
work: evolution-record serves only a call with no sidecar to finalize (a no-op),
presence-tick only a call it can record the way the script does, and context-reads-record
only a call whose file_path, session and ranged-read flag it reads the way the wrapper does.
A gate (_GATE_HOOKS) is its script's own evaluate(), and declines when that cannot judge.

context-reads-record on PostToolUse WRITES the session's tracker file, with the engine the
script ends in (core/scripts/context_reads.py), so there is no second implementation of what
it records. presence-tick on PostToolUse is the other served pair that writes. presence-tick.sh forces
STORAGE_BACKEND=local for its append (g-115-8533) because the presence store and the
changelog are machine-local, while this daemon inherits the box's backend. The handler
therefore does the script's writes with LocalBackend's lock and append, never through
get_backend(), and declines (409) any call whose locks are not free within a quarter second.

bash-edit-record on PostToolUse[Bash] writes the agent's edit log and the cursor beside it, with the engine the script's body calls
(core/scripts/_bash_edit_record.py). The handler settles what the wrapper settles in bash (the cursor window) and declines a call
whose payload does not name the envelope's session.

tree-sync-check on PostToolUse[Write|Edit|MultiEdit] appends to that same log the row uncommitted-edits-record.sh appends, byte for byte, for
every call that is not a knowledge-tree node. A tree node is declined before anything is written: its Layer A front-matter sync stays in the script.
"""
from __future__ import annotations

import contextlib
import datetime
import hashlib
import importlib.util
import json
import os
import re
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from ..agent_paths import AGENTS_PARENT_DIR, assert_not_cruft

MAX_ENVELOPE_BYTES = 4 * 1024 * 1024
ENVELOPE_VERSION = 1

_AGENT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
# The same unsafe-sid set _shared_tick.maybe_tick and presence-tick.py apply.
_UNSAFE_SID_CHARS = ("/", "\\", "\n", "\r", " ")
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:[\\/]")

# (exit_code, stdout, stderr) — what the hook script would have produced.
Result = Tuple[int, str, str]
PASS: Result = (0, "", "")


def _reject(status: int, code: str, detail: str, fields=()):
    from ..server import Response  # local import — avoids cycle at module load
    return Response.json(
        {"error": code, "detail": detail, "fields": sorted(fields)}, status=status)


def _bad_fields(env: dict) -> list:
    bad = []
    if env.get("v") != ENVELOPE_VERSION:
        bad.append("v")
    for key in ("agent", "sid", "cwd", "event", "hook_id"):
        value = env.get(key)
        if not isinstance(value, str) or not value.strip():
            bad.append(key)
    agent = env.get("agent")
    if isinstance(agent, str) and agent.strip() and not _AGENT_RE.match(agent):
        bad.append("agent")
    sid = env.get("sid")
    if isinstance(sid, str) and sid.strip() and (
            any(c in sid for c in _UNSAFE_SID_CHARS) or ".." in sid):
        bad.append("sid")
    cwd = env.get("cwd")
    if isinstance(cwd, str) and cwd.strip() and not (
            cwd.startswith("/") or _WINDOWS_DRIVE_RE.match(cwd)):
        bad.append("cwd")
    if not isinstance(env.get("payload"), dict):
        bad.append("payload")
    return sorted(set(bad))


def _liveness_tick(ctx, env: dict, via: str) -> None:
    """The shared liveness-tick decision presence-tick.py makes (Step 3b) on either event.

    The script resolves the agent by scanning session bindings; here the envelope
    carries it. ctx.paths and the import are NOT wrapped: if they fail the
    caller gets a 500 and runs the script, which is the parity-correct answer.
    """
    import _shared_tick
    _shared_tick.maybe_tick(
        env["agent"], env["sid"], ctx.paths.state_dir, ctx.paths.project_root,
        Path(_shared_tick.__file__).resolve().parent,
        full_allowed=False, via=via)


def _presence_tick_pre_tool(ctx, env: dict) -> Result:
    """presence-tick.py main() for a PreToolUse payload ().

    The script's PreToolUse path is: no tool_name -> nothing; Bash -> nothing,
    because bash-agent-inject ticks a Bash call's start and two emitters on one
    event can race through the carrier's shared .tmp; otherwise make the shared
    liveness-tick decision and return without writing a presence record.
    """
    tool_name = env["payload"].get("tool_name", "")
    if not tool_name or tool_name == "Bash":
        return PASS
    _liveness_tick(ctx, env, "pre-tool")
    return PASS


# --- presence-tick on PostToolUse ( u6) ---------------------------------------------------------
#
# presence-tick.py main() for a PostToolUse payload: the same liveness tick, then the record. The record's
# goal_id is the goal the calling session executes (_executing_goal's rule over the agent's team-state row,
# ), its seq the next number in a counter file, and it is appended to
# world/presence/<agent>.jsonl, followed by one row in world/changelog.jsonl. The launcher runs the script
# with STORAGE_BACKEND=local () because both files are machine-local, and under this daemon's own
# backend those writes would be lock-table round trips plus a whole-object rewrite of a 12 MB file
# (guard-6904). So they are done as the pinned script does them, with LocalBackend's lock and append.
# test_hooks_eval.py drives the same scenarios through the script and through this handler over one staged
# world and compares every byte they leave behind; that comparison is what keeps the two in step.

# The caller waits 2 s and the script waits up to 10 s for a lock, so a handler that queued would still be
# writing after the caller had run the script itself: two records for one call. A lock that is not free
# within this is declined (409) before anything is written, and the script takes the call.
_LOCK_WAIT_S = 0.25
_LOCK_POLL_S = 0.005

# The goal_id read parses the whole team-state core file (116 KB, about 48 ms of pure-Python YAML on a fleet box)
# and the agent's row beside it. Done per call in this process it would hold the interpreter lock that long
# on every tool call of every Body. The row's in_flight and in_flight_bodies are a function of those two files,
# so they are kept while neither changes (inode, size and mtime_ns of each) and for at most the TTL, as a bound
# on a rewrite that left all three unchanged. On a miss they are read by read_agent_row itself, the function the
# scripts call. The goal is picked from them on every call, for the calling session, by the rule the scripts use
# (core/scripts/_executing_goal.py): its own in_flight_bodies row, else in_flight when it is the session the
# loop runs in (running-session-id), else none. The agent-keyed in_flight alone named the loop's goal on a chat
# session's or a worker's records ().
# The TTL is only that bound: production writers replace each file atomically (new inode, new mtime), so a
# change is seen by the signature, not by the clock. At 30 s the clock, not a change, forced 11 of the 43
# Post calls in an 8-minute live window to parse again (plan section 12 item 4); it is 300 s since u7.
_GOAL_ID_TTL_S = 300.0
_GOAL_ID_CAP = 256
_goal_ids: Dict[Tuple[str, str], tuple] = {}
_goal_ids_lock = threading.Lock()


def _file_sig(p: Path):
    try:
        st = p.stat()
    except OSError:
        return None
    return (st.st_ino, st.st_size, st.st_mtime_ns)


def _agent_flight(world: Path, agent: str) -> dict:
    """The in_flight and in_flight_bodies of the agent's team-state row, {} when it has none or it cannot be read."""
    import _team_state
    core = world / "team-state.yaml"
    try:
        sig = (_file_sig(_team_state.row_path(world, agent)), _file_sig(core))
    except ValueError:                      # read_agent_row answers {} for a name that has no row path
        return {}
    key, now = (str(world), agent), time.monotonic()
    hit = _goal_ids.get(key)
    if hit is not None and hit[0] == sig and now - hit[1] < _GOAL_ID_TTL_S:
        return hit[2]
    try:
        status = _team_state.read_agent_row(world, agent, core_path=core) or {}
        flight = {k: status[k] for k in ("in_flight", "in_flight_bodies") if k in status}
    except Exception:                       # the scripts' own fail-open: no goal_id is not a lost record
        return {}
    with _goal_ids_lock:
        if key not in _goal_ids and len(_goal_ids) >= _GOAL_ID_CAP:
            _goal_ids.pop(next(iter(_goal_ids)))
        _goal_ids[key] = (sig, now, flight)
    return flight


def _executing_goal_id(world: Path, agent: str, sid: str, state_dir: Path) -> str:
    """The goal session `sid` executes, "" when it executes none: Step 4 of presence-tick.py and the goal of
    uncommitted-edits-record.sh, both by core/scripts/_executing_goal.py (g-378-18813)."""
    import _executing_goal
    return _executing_goal.executing_goal_from_row(
        _agent_flight(world, agent), sid, _executing_goal.read_reducer_sid(state_dir)) or ""


class _Busy(Exception):
    """A lock the handler needs was not free within _LOCK_WAIT_S."""


@contextlib.contextmanager
def _local_lock(path: Path):
    """The daemon's in-process lock for `path`, then the sibling .lock file the script's LocalBackend takes.

    The in-process lock is the one every other daemon writer of `path` holds, and the .lock file is the one the
    hook scripts hold (they run STORAGE_BACKEND=local); file_locks.locked takes the same pair, but with an
    unbounded wait and the daemon backend's lock where this takes LocalBackend's. Raises _Busy when either is
    not free in time.
    """
    from storage_backend import LocalBackend
    from .. import file_locks
    thread_lock = file_locks.manager().get(path)
    if not thread_lock.acquire(timeout=_LOCK_WAIT_S):
        raise _Busy(f"{path}: in-process lock")
    try:
        backend, lock_path = LocalBackend(), path.with_suffix(".lock")
        deadline = time.monotonic() + _LOCK_WAIT_S
        while True:
            try:
                backend.acquire_lock(lock_path, timeout=0)
                break
            except TimeoutError:
                if time.monotonic() >= deadline:
                    raise _Busy(f"{lock_path}: lock file") from None
                time.sleep(_LOCK_POLL_S)
        try:
            yield
        finally:
            backend.release_lock(lock_path)
    finally:
        thread_lock.release()


def _changelog_row(world: Path, file_path: Path) -> None:
    """The row _fileops.append_changelog writes after the script's append, and as best-effort as it is.

    The script's hook environment has no MIND_AGENT, so _fileops attributes the write to 'system'; the row
    keeps that attribution. A lock that is not free in time or a failed write drops the row and says so.
    """
    from _fileops import _note_changelog_drop, changelog_rel_path
    base = world.resolve()
    changelog = base / "changelog.jsonl"
    rel = changelog_rel_path(base, file_path)
    entry = {"timestamp": datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"), "agent": "system",
             "file": rel, "action": "edit", "summary": "", "lines_changed": 1}
    try:
        with _local_lock(changelog):
            with open(changelog, "a", encoding="utf-8") as f:  # raw-append-guard-exempt: mirrors presence-tick.sh, which forces STORAGE_BACKEND=local for this append (); materialize-or-not is 's call
                f.write(json.dumps(entry, ensure_ascii=True) + "\n")
    except _Busy as exc:
        _note_changelog_drop(rel, "edit", TimeoutError(str(exc)), "lock")
    except OSError as exc:
        _note_changelog_drop(rel, "edit", exc, "append")


def _presence_tick_post_tool(ctx, env: dict) -> Optional[Result]:
    """presence-tick.py main() for a PostToolUse payload (see the block comment above).

    Declined (None -> 409), so the script takes the call, when the daemon could not do what the script does:
    the payload names no session or another one, the session has no binding under the envelope's agent (the
    script's own agent resolution would find another or none), a field carries an unpaired surrogate (the
    script's write gate refuses it after consuming a seq number), or a lock was not free in time. Nothing is
    written before a decline except the liveness tick, which the script repeats as a no-op inside its window.

    The record's phase is "" because the script runs without MIND_AGENT (the launcher does not hop when it
    is set), so it has no agent dir to read a phase from.
    """
    payload, agent, sid = env["payload"], env["agent"], env["sid"]
    tool_name = payload.get("tool_name", "")
    if not tool_name:
        return PASS
    if payload.get("session_id") != sid or not (ctx.paths.session_dir(sid) / "binding.yaml").is_file():
        return None
    from _fileops import _validate_no_surrogates
    from storage_backend import LocalBackend
    world = ctx.paths.world
    presence_dir = world / "presence"
    presence_path, seq_file = presence_dir / f"{agent}.jsonl", presence_dir / f".seq-{agent}"
    goal_id = _executing_goal_id(world, agent, sid, ctx.paths.state_dir)
    try:
        _validate_no_surrogates({"tool": tool_name, "goal_id": goal_id, "session_id": sid}, presence_path)
    except ValueError:
        return None
    _liveness_tick(ctx, env, "post-tool")
    try:
        assert_not_cruft(presence_dir, "mkdir (hooks_eval presence-tick)")
        presence_dir.mkdir(parents=True, exist_ok=True)
    except Exception:
        return PASS
    try:
        with _local_lock(presence_path):
            seq = 0
            try:
                if seq_file.exists():
                    seq = int(seq_file.read_text().strip() or "0")
            except Exception:
                seq = 0
            seq += 1
            try:
                seq_file.write_text(str(seq))
            except Exception:
                pass
            LocalBackend().append_jsonl_record(presence_path, {
                "ts": datetime.datetime.now().isoformat(timespec="seconds"),
                "agent": agent, "tool": tool_name, "goal_id": goal_id, "phase": "",
                "seq": seq, "session_id": sid,
            })
            _changelog_row(world, presence_path)
    except _Busy:
        return None
    except OSError:
        pass                                # the script's append is inside a bare except: a record that cannot be written is lost
    return PASS


# The tools evolution-record.py acts on; it returns early for any other tool_name.
_EVOLUTION_TOOLS = ("Write", "Edit", "MultiEdit")


def _is_absolute_path(p: str) -> bool:
    """Twin of hook_helpers.is_absolute_path: POSIX, drive-letter and UNC forms."""
    return bool(p) and ((len(p) >= 2 and p[1] == ":") or p.startswith("/") or p.startswith("\\\\"))


def _path_key(abs_path: str) -> str:
    """Twin of path_key() in evolution-prepare.py / evolution-record.py: it names the sidecar."""
    return hashlib.sha256(str(abs_path).encode("utf-8")).hexdigest()[:6]


def _evolution_record_post_tool(ctx, env: dict) -> Optional[Result]:
    """evolution-record.py main(), as far as the question "is there anything to do?".

    The script finalizes the sidecar that evolution-prepare.py wrote before the edit.
    Every branch up to that sidecar is a silent no-op: not a Write/Edit/MultiEdit,
    no file_path, a relative file_path, or no pending-evolution-<key>.json for the
    resolved path. The daemon answers exactly those with the silent pass and DECLINES
    (None -> 409) when the sidecar exists, because finalizing it (hashing, diffing,
    classifying, appending a stream row) is the script's real work and has one
    implementation. The agent comes from the envelope; the wrapper resolves it in the
    script's own order (env, then session binding).

    A path the daemon cannot resolve the way the script would is declined too: a
    drive-letter or UNC form resolves against the process cwd, which differs between
    the daemon and the hook, and any OSError/ValueError from resolve() or the stat is
    the script's to handle (it fails open to a no-op).
    """
    payload = env["payload"]
    if (payload.get("tool_name") or "") not in _EVOLUTION_TOOLS:
        return PASS
    tool_input = payload.get("tool_input") or {}
    file_path = tool_input.get("file_path") if isinstance(tool_input, dict) else None
    if not (isinstance(file_path, str) and file_path):
        return PASS
    if not _is_absolute_path(file_path):
        return PASS
    if not file_path.startswith("/"):
        return None
    try:
        key = _path_key(str(Path(file_path).resolve()))
        sidecar = ctx.paths.state_dir / f"pending-evolution-{key}.json"
        return None if sidecar.exists() else PASS
    except (OSError, ValueError, RuntimeError):
        return None


# --- context-reads-record on PostToolUse[Read] ( u22) -------------------------------------------
#
# context-reads-record.sh ends in `context-reads.py record`, and since the u21 engine split that CLI only parses its
# arguments and calls core/scripts/context_reads.py. This handler calls the SAME engine function (run_record), so
# what a call does to the tracker is the script's by construction. What is left to keep in step is the seam: the
# Scope (the CLI builds it from _paths at import, here it is built per request from ctx.paths, because this process
# serves many agents) and the three arguments the wrapper extracts from the payload. Both are pinned against the CLI
# in test_hook_eval_context_reads.py, which drives the same call sequences through the CLI and through this endpoint
# and compares every tracker byte.
#
# Only the recorder is served, because it is the one family member with no early exit of its own: every Read pays its
# interpreter. context-reads-gate.sh and context-reads-invalidate.sh already leave in bash for a path out of their
# scope (plan section 16: a script path costs 5.2 and 4.0 ms), and a hop placed ahead of that hint would turn those
# few ms into a round trip. They can be served only AFTER the hint, which needs the bash payload reader to hand the
# payload on.


def _context_reads_scope(ctx):
    """The engine's path context for the request's agent, built the way the CLI builds its own.

    The CLI reads AGENT_WRITE_PATH once at import; a CLI process lives for one call, so reading the agent's
    local-paths.conf on every request is the same behaviour.
    """
    import context_reads
    from _path_roots import compute_allowed_roots, read_paths_conf
    paths = ctx.paths
    write_roots = tuple(root for label, root in compute_allowed_roots(
        "", read_paths_conf(paths.agent / "local-paths.conf")) if label == "AGENT_WRITE_PATH")
    return context_reads.Scope.from_paths(
        project_root=paths.project_root, world=paths.world, meta=paths.meta, agent=paths.agent,
        agent_name=paths.agent_name, agent_write_roots=write_roots)


def _context_reads_args(env: dict):
    """The (file_path, session_id, partial) the wrapper hands context-reads.py, or None to decline.

    "" for file_path is the wrapper's "nothing to record" exit. Declined, so the wrapper's own parse and the
    script take the call: a payload whose tool_input or file_path is not what the wrapper's python line expects
    (it would fail or stringify it), a payload naming no session (the script then falls back to an environment the
    daemon does not have), a session id the wrapper's `sid|path` split cannot carry, a path that is not absolute
    (the script resolves it against the hook's cwd, which is not this process's) and a path with a control
    character (the wrapper passes it through a shell variable and an argv).
    """
    payload = env["payload"]
    tool_input = payload.get("tool_input", {})
    if not isinstance(tool_input, dict):
        return None
    file_path = tool_input.get("file_path", "")
    if not isinstance(file_path, str):
        return None
    sid = payload.get("session_id")
    if not (isinstance(sid, str) and sid == env["sid"]) or "|" in sid:
        return None
    if file_path and (not file_path.startswith("/") or any(ord(c) < 32 or ord(c) == 127 for c in file_path)):
        return None
    partial = any(tool_input.get(key) is not None for key in ("offset", "limit", "pages"))
    return file_path, sid, partial


def _context_reads_record_post_tool(ctx, env: dict) -> Optional[Result]:
    """context-reads-record.sh for a PostToolUse[Read] payload: record the read in the session's tracker."""
    args = _context_reads_args(env)
    if args is None:
        return None
    file_path, sid, partial = args
    if not file_path:
        return PASS
    import context_reads
    return context_reads.run_record(_context_reads_scope(ctx), file_path, session_id=sid, partial=partial)


# --- bash-edit-record on PostToolUse[Bash] ( u29) -----------------------------------------------
#
# bash-edit-record.sh settles three things in bash (the agent's session dir, the cursor window, the session id) and then starts
# bash-edit-record.py once, which calls record() in core/scripts/_bash_edit_record.py. This handler settles the same three from the
# envelope (the session dir needs no check of its own: see the first run below) and calls the SAME function, so what a call appends
# to uncommitted-edits.jsonl is the script's by construction. What is left to keep in step is the seam, the wrapper's cursor protocol
# below (a first run records nothing, a corrupt cursor is a two-minute window, the cursor moves BEFORE the scan).
# test_hook_eval_bash_edit_record.py drives the wrapper and this endpoint through the same sequences and compares the log, the
# cursor and the windows byte for byte.
#
# The agent is the envelope's (the client found it the wrapper's way: $MIND_AGENT, then the session binding); the project root and the
# sessions/ directory come from ctx.paths, which is the wrapper's PROJECT_ROOT whenever the daemon and the hook run from one checkout.
# Declined (409, the wrapper then runs): a payload that names no session, or another one than the envelope (the wrapper reads the id
# from the payload itself), and a cursor file holding a NUL byte (bash drops it from $(<file); not worth reproducing).

_BASH_EDIT_CURSOR = ".bash-edit-cursor"
_CURSOR_DIGITS = re.compile(r"[0-9]+")


def _write_bash_edit_cursor(path: Path, epoch: int) -> None:
    """The wrapper's `printf '%s\\n' "$now_epoch" > "$cursor_path" 2>/dev/null || true`."""
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"{epoch}\n")
    except OSError:
        pass


# The scan is the slow half: the stat walk over core/ and .claude/ is ~0.1 s on a fleet box and, measured on a vessel workspace
# on the shared filesystem (, 5,483 files), 4.1 s cold and 0.2 s warm; the hook client gives up at 2 s. So the reply does NOT
# wait for it: the cursor moves, the call is queued, and one worker thread per agent runs record() calls one at a time. A call that
# arrives while a scan runs is queued behind it (a re-run, never a second concurrent scan); a queue past _BASH_EDIT_QUEUE_MAX is
# folded into its last entry (widest window), so a burst cannot grow without bound. The worker outlives its queue by
# _BASH_EDIT_IDLE_S, so a run of Bash calls is served by one thread, not a thread started and ended per call (a thread per call
# widened the daemon's RSS band past the leak a census must read: , test_daemon_rss_census.py).
#
# "A duplicate, never a loss" (_bash_edit_record.py) across a daemon exit: the cursor moves before the reply, so a daemon that dies
# with a scan still queued would lose that window for good. So before the cursor moves, the OLDEST cursor of the unscanned calls is
# written to .bash-edit-pending, and the file is removed only once the queue has drained. The file, the cursor and the queue move
# under one lock, so a worker that finds its queue empty never removes a window a call has named and not yet queued. A call that
# finds the file while this process has no scan queued or running (a dead daemon's leftover) scans from the older cursor; record()
# dedups on (file, mtime), so what that covers twice is a duplicate, not a loss. A worker that cannot be started is the old
# behaviour: the scan runs inline, before the reply.

_BASH_EDIT_PENDING = ".bash-edit-pending"
_BASH_EDIT_QUEUE_MAX = 32
_BASH_EDIT_IDLE_S = 60.0                             # how long a worker with an empty queue waits for the next call before it exits
_bash_edit_cv = threading.Condition()
_bash_edit_workers: Dict[str, dict] = {}             # key: the agent's log path; value: {"queue": [kwargs], "running": bool, "busy": bool}


def _run_bash_edit_record(kwargs: dict) -> None:
    try:
        import _bash_edit_record
        _bash_edit_record.record(**kwargs)
    except Exception:
        pass                                         # the wrapper's `|| true`: a row that cannot be made is lost, the command is not


def _bash_edit_worker_loop(key: str, pending_path: Path) -> None:
    idle_until = None
    while True:
        with _bash_edit_cv:
            st = _bash_edit_workers[key]
            st["busy"] = False
            if not st["queue"]:
                if idle_until is None:               # the queue has just drained
                    try:
                        pending_path.unlink()        # every window the file named has been scanned
                    except OSError:
                        pass
                    _bash_edit_cv.notify_all()       # a drain waiting on this worker
                    idle_until = time.monotonic() + _BASH_EDIT_IDLE_S
                left = idle_until - time.monotonic()
                if left <= 0:
                    st["running"] = False            # the queue is empty and the flag drops under one lock: no call is stranded
                    if _bash_edit_workers.get(key) is st:
                        del _bash_edit_workers[key]
                    return
                _bash_edit_cv.wait(left)
                continue
            idle_until = None
            kwargs = st["queue"].pop(0)
            st["busy"] = True
        _run_bash_edit_record(kwargs)                # outside the lock: the scan is the slow part


def _close_folded_window(kwargs: dict) -> None:
    """A call folded into the queue's last entry gives up its own record() run, and with it the close of its command's window
    (record() closes it once its rows are written). Close it here, so an ended command is not read as a running one until its window expires.
    What the command changed is still scanned, by the widened window; it is credited to an open window or to none."""
    try:
        import _bash_edit_record
        import _bash_inflight
        sid = _bash_edit_record.clean_sid(kwargs["sid"])
        if kwargs["sroot"] and sid and kwargs["key"]:
            _bash_inflight.close_window(os.path.join(kwargs["sroot"], sid), kwargs["key"])
    except Exception:
        pass


def _enqueue_bash_edit_record(kwargs: dict, pending_path: Path, cursor_path: Path) -> list:
    """Name the unscanned window in the pending file, move the cursor and queue one record() call on the agent's single worker,
    under one lock. Returns the calls the caller must scan inline: none, unless no worker could be started."""
    key = kwargs["logp"]
    folded = None
    with _bash_edit_cv:
        st = _bash_edit_workers.setdefault(key, {"queue": [], "running": False, "busy": False})
        pending_cur = kwargs["cur"]
        try:
            older = pending_path.read_text(encoding="utf-8").strip()
            if _CURSOR_DIGITS.fullmatch(older):
                if st["queue"] or st["busy"]:
                    pending_cur = min(pending_cur, int(older))                   # this process's worker still owns those windows
                else:
                    kwargs["cur"] = pending_cur = min(pending_cur, int(older))   # a dead daemon's leftover: scan from it, a duplicate at worst
        except OSError:
            pass
        try:
            pending_path.write_text(f"{pending_cur}\n", encoding="utf-8")
        except OSError:
            pass                                     # no file: a daemon exit before the scan loses the window, as the wrapper's crash does
        _write_bash_edit_cursor(cursor_path, kwargs["nowe"])             # advanced BEFORE the scan, as in the wrapper
        if len(st["queue"]) >= _BASH_EDIT_QUEUE_MAX:
            last = st["queue"][-1]
            last["cur"] = min(last["cur"], kwargs["cur"])
            last["nowe"] = max(last["nowe"], kwargs["nowe"])
            folded = kwargs
        else:
            st["queue"].append(kwargs)
        _bash_edit_cv.notify_all()                   # a worker waiting with an empty queue
        start = not st["running"]
        st["running"] = True
    if folded is not None:
        _close_folded_window(folded)
    if not start:
        return []
    try:
        threading.Thread(target=_bash_edit_worker_loop, args=(key, pending_path), name="bash-edit-record", daemon=True).start()
    except Exception:
        with _bash_edit_cv:
            st["running"] = False
            stranded, st["queue"] = st["queue"], []   # every call queued behind the failed start, not only this one
            _bash_edit_cv.notify_all()
        return stranded
    return []


def drain_bash_edit_worker(timeout: float = 30.0) -> bool:
    """Wait until no bash-edit-record scan is queued or running (tests, a clean exit). True when idle. A worker waiting for its
    next call with an empty queue is idle."""
    deadline = time.monotonic() + timeout
    with _bash_edit_cv:
        while any(st["busy"] or st["queue"] for st in _bash_edit_workers.values()):
            left = deadline - time.monotonic()
            if left <= 0:
                return False
            _bash_edit_cv.wait(left)
    return True


def _bash_edit_record_post_tool(ctx, env: dict) -> Optional[Result]:
    """bash-edit-record.sh for a PostToolUse[Bash] payload: record the framework files changed since the agent's cursor."""
    payload = env["payload"]
    sid = payload.get("session_id")
    if not (isinstance(sid, str) and sid == env["sid"]):
        return None
    import _bash_edit_record                         # before any write: an import that fails is a 500 and the wrapper runs whole
    paths = ctx.paths
    state_dir = paths.state_dir
    cursor_path = state_dir / _BASH_EDIT_CURSOR
    pending_path = state_dir / _BASH_EDIT_PENDING
    now = int(time.time())
    if not cursor_path.is_file():                    # first run: set the cursor and record nothing. Where the session dir
        _write_bash_edit_cursor(cursor_path, now)    # is missing (the wrapper's `[ -d ] || exit 0`) the write fails and nothing is made
        return PASS
    try:
        raw = cursor_path.read_bytes()
    except OSError:
        raw = b""
    if b"\0" in raw:
        return None
    text = raw.decode("utf-8", "replace").rstrip("\n")                   # $(<file) drops every trailing newline
    cur = int(text) if _CURSOR_DIGITS.fullmatch(text) else now - 120     # a corrupt cursor is a small window
    kwargs = dict(
        proot=str(paths.project_root), logp=str(state_dir / "uncommitted-edits.jsonl"), cur=cur, nowe=now, sid=sid,
        sroot=str(paths.sessions_root), key=_bash_edit_record.payload_key(payload))
    inline = _enqueue_bash_edit_record(kwargs, pending_path, cursor_path)   # moves the pending file and the cursor first
    if inline:                                       # no worker could be started: the inline scan of old
        for kw in inline:
            _run_bash_edit_record(kw)
        try:
            pending_path.unlink()
        except OSError:
            pass
    return PASS


# --- lock-symmetry-lint on PostToolUse[Write|Edit|MultiEdit] ( u31) -----------------------------------
#
# lock-symmetry-lint.sh --quiet --force reads no stdin, always exits 0, and prints nothing unless an ACQUIRE site of the scripts under
# core/scripts and world/scripts has no RELEASE. This handler answers that silent case from core/scripts/_lock_symmetry_lint.py, the
# engine the CLI runs, with the verdict kept per corpus of (path, mtime_ns, ctime_ns, size): an unchanged corpus costs one stat per script, a
# changed one is scanned again. Declined (409, the launcher then runs the script and it prints what it always printed): a corpus with an
# orphan, and any error reading the corpus. The root is ctx.paths.project_root, the launcher's PROJECT_ROOT whenever the daemon and the
# hook run from one checkout.

def _lock_symmetry_lint_post_tool(ctx, env: dict) -> Optional[Result]:
    import _lock_symmetry_lint                       # an import that fails is a 500 and the launcher runs whole
    try:
        clean = _lock_symmetry_lint.corpus_is_clean(ctx.paths.project_root)
    except Exception:
        return None
    return PASS if clean else None


# --- tree-sync-check on PostToolUse[Write|Edit|MultiEdit] ( u32) ----------------------------------------
#
# tree-sync-check.sh does two things for a written file. For EVERY file it chains uncommitted-edits-record.sh, which appends one row to the
# agent's uncommitted-edits.jsonl when the file is a neutral path: under the project root, outside agents/, world/ and meta/, and existing.
# For a knowledge-tree node only, it then runs Layer A, the front-matter sync under a file lock, and the index advisory. Of the Write, Edit
# and MultiEdit calls of six sessions on this fleet, 2 of 2,755 were tree nodes.
#
# This handler serves every call that is not a tree node: it appends the row the script appends, with the script's bytes, and answers the
# silent pass. A tree node is declined (409) before anything is written, so the script does BOTH halves of that call, as it always did. So is
# any call the handler cannot read the way the script does: a tool_input or file_path that is not a plain string, a path that is not absolute
# or carries a backslash or a control character, a session with no binding under the envelope's agent, and
# a path outside the daemon's project root that resolves into it (a project reached through a link: the script's PROJECT_ROOT is the link's
# name, this process's the target's). On Windows the payload carries a drive-letter path (C:\... or C:/...), which is read as the record
# script reads it, with forward slashes and the drive as /c, and matched against the project root spelled the same way ().
#
# The row's goal_id is the goal the EDITING session executes, keyed on the payload's session id, by the rule both twins import from
# core/scripts/_executing_goal.py (): the agent-keyed in_flight alone stamped a chat session's and a worker's edits with the
# loop's goal. test_hook_eval_tree_sync_check.py drives the REAL script (hop off, the environment a hook gets) and this handler through
# the same calls over one staged project and compares the log byte for byte.

_TREE_NODE = re.compile(r".*knowledge/tree/.*\.md", re.S)       # the script's `case "$file_path" in *knowledge/tree/*.md)`
_ROW_SID = re.compile(r"[A-Za-z0-9_-]*")                         # the script writes no session id with any other character in it
_EDIT_LOG = "uncommitted-edits.jsonl"


def _edit_row(rel: str, mtime: int, edit_ts: str, goal_id: str, sid: str) -> bytes:
    """The line uncommitted-edits-record.sh printf's: its format, its escaping of a quote (a path with a backslash never gets here), and nothing else.
    `"rec":2` is the recorder version marker g-353-13742 adds to EVERY row, so the gate can prove a session ran under a recorder that logs world scripts."""
    esc = rel.replace('"', '\\"')
    row = '{"file":"%s","mtime":%d,"edit_ts":"%s","goal_id":"%s","sid":"%s","rec":2}\n' % (esc, mtime, edit_ts, goal_id, sid)
    return row.encode("utf-8")


def _world_script_row(abs_path: str, mtime: int, edit_ts: str, goal_id: str, sid: str) -> bytes:
    """The line uncommitted-edits-record.sh printf's for a WORLD SCRIPT outside the project root ():
    the absolute path in `file` (own_writes matches it against the scripts dir, which has no project-root prefix),
    plus `"world_script":true` and the `"rec":2` version marker. Byte-identical to the script's branch."""
    esc = abs_path.replace('"', '\\"')
    row = '{"file":"%s","mtime":%d,"edit_ts":"%s","goal_id":"%s","sid":"%s","world_script":true,"rec":2}\n' % (esc, mtime, edit_ts, goal_id, sid)
    return row.encode("utf-8")


def _msys_form(p: str) -> str:
    """`C:\\a\\b` or `C:/a/b` as `/c/a/b`: the form uncommitted-edits-record.sh matches against its PROJECT_ROOT, a Git Bash `pwd`."""
    p = p.replace("\\", "/")
    return "/" + p[0].lower() + p[2:] if p[1:2] == ":" else p


def _append_row(path: Path, row: bytes) -> None:
    """One whole row at the end of the file, whoever else is appending.

    POSIX: O_APPEND and one write(2). Windows: the C runtime's O_APPEND seeks and then writes, so concurrent appends overwrite each
    other (8 threads on one file lost 968 of 4,000 rows), and its os.open is text mode, which writes CRLF. A handle opened for
    FILE_APPEND_DATA alone is the atomic append (4,000 of 4,000, also with a Git Bash `>>` appending to the same file; g-115-15991).
    """
    if os.name == "nt":
        import _winapi
        # FILE_APPEND_DATA, shared with every reader, writer and rename, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL
        handle = _winapi.CreateFile(str(path), 0x0004, 0x0007, _winapi.NULL, 4, 0x0080, _winapi.NULL)
        try:
            _winapi.WriteFile(handle, row)
        finally:
            _winapi.CloseHandle(handle)
        return
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o666)
    try:
        os.write(fd, row)
    finally:
        os.close(fd)


def _tree_sync_check_post_tool(ctx, env: dict) -> Optional[Result]:
    payload, sid = env["payload"], env["sid"]
    tool_input = payload.get("tool_input", {})
    if not isinstance(tool_input, dict) or payload.get("session_id") != sid:
        return None
    file_path = tool_input.get("file_path", "")
    if not isinstance(file_path, str):
        return None
    if not file_path:
        return PASS                                  # the script's `[ -z "$file_path" ] && exit 0`
    native_path = file_path                          # the payload's spelling: what this process can stat ()
    if os.name == "nt" and _WINDOWS_DRIVE_RE.match(file_path):
        file_path = _msys_form(file_path)
    if not file_path.startswith("/") or "\\" in file_path or any(ord(c) < 32 or ord(c) == 127 for c in file_path):
        return None
    if _TREE_NODE.fullmatch(file_path):
        return None                                  # Layer A is the script's
    paths = ctx.paths
    if not AGENTS_PARENT_DIR or not (paths.session_dir(sid) / "binding.yaml").is_file():
        return None                                  # no binding: the script's agent would be another one, or none
    row_sid = sid if _ROW_SID.fullmatch(sid) else ""  # the script blanks any other id before it reads the goal and writes the row
    root = _msys_form(str(paths.project_root)) if os.name == "nt" else str(paths.project_root)
    if not file_path.startswith(root + "/"):         # the script's `/*) exit 0` for a path outside its PROJECT_ROOT
        # : a path outside the root may still be a WORLD SCRIPT — the one outside-root class the
        # close-time domain-suite gate must attribute. The script records it (absolute `file` +
        # "world_script":true + "rec":2) when it sits under the resolved WORLD_DIR/scripts; this handler must
        # emit the SAME row or the parity test's byte-compare fails. Every other outside-root path is dropped.
        ws_dir = _msys_form(str(paths.world)) if os.name == "nt" else str(paths.world)
        if ws_dir and file_path.startswith(ws_dir.rstrip("/") + "/scripts/"):
            try:
                mtime = int(os.path.getmtime(native_path))
            except Exception:
                return PASS                          # a path with no file has no mtime: the script's `print(0)`
            if mtime == 0:
                return PASS
            goal_id = _executing_goal_id(paths.world, env["agent"], row_sid, paths.state_dir)
            goal_text = json.dumps(goal_id, ensure_ascii=False).replace('"', "")
            if goal_text == "null":
                goal_text = ""
            try:
                row = _world_script_row(file_path, mtime, datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
                                        goal_text, row_sid)
            except UnicodeEncodeError:
                return None
            try:
                assert_not_cruft(paths.state_dir, "mkdir (hooks_eval edit log)")
                paths.state_dir.mkdir(parents=True, exist_ok=True)
                _append_row(paths.state_dir / _EDIT_LOG, row)
            except OSError:
                pass
            return PASS
        real = os.path.normcase(os.path.realpath(native_path))
        return None if real.startswith(os.path.normcase(os.path.realpath(paths.project_root)) + os.sep) else PASS
    rel = file_path[len(root) + 1:]
    if not rel:
        return None
    if rel.startswith("/") or rel.split("/", 1)[0] == AGENTS_PARENT_DIR or rel.startswith(("world/", "meta/")):
        return PASS                                  # not a neutral path
    try:
        mtime = int(os.path.getmtime(native_path))
    except Exception:
        return PASS                                  # a path with no file (a broken link too) has no mtime: the script's `except Exception: print(0)`
    if mtime == 0:
        return PASS
    goal_id = _executing_goal_id(paths.world, env["agent"], row_sid, paths.state_dir)
    goal_text = json.dumps(goal_id, ensure_ascii=False).replace('"', "")      # the script's json.dumps(gid).replace('"', "")
    if goal_text == "null":
        goal_text = ""
    try:
        row = _edit_row(rel, mtime, datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"), goal_text, row_sid)
    except UnicodeEncodeError:
        return None
    try:
        assert_not_cruft(paths.state_dir, "mkdir (hooks_eval edit log)")
        paths.state_dir.mkdir(parents=True, exist_ok=True)
        _append_row(paths.state_dir / _EDIT_LOG, row)
    except OSError:
        pass                                         # the script's `>> "$log_path" 2>/dev/null || true`: a row that cannot be made is lost
    return PASS


# --- PreToolUse gates whose verdict is a function of the call alone () --------------------------
#
# Each of these gates puts its verdict in evaluate(payload, env), and its main() is finish(evaluate(..., os.environ))
# (hook_helpers), so what the script prints for a call is that function's return value. The handler calls the same
# function: there is no second implementation to drift. Listed are gates that read only the payload and modules
# shipped beside them, and (_FILE_GATES) the file the call names by absolute path. A gate that reads the caller's environment
# or repository needs the caller's process and is not listed; _NoCallerEnv turns any environment read by a listed gate into a decline, so one that starts to
# read it goes back to the script instead of being judged on an empty environment.
#
# Declined (409, the launcher then runs the script, which fails open or closed as it always has): the gate could not
# judge (evaluate returns None), it raised, or its module did not load.
#
# The daemon serves the code it loaded: these gate files and hook_helpers are in mind-api-code-changed.sh's list
# (their predicates are underscore modules, already covered), so a commit or merge that touches one recycles it.

# Gates that also read the file the call names, by the absolute path in the payload, on this box's disk (class A of
# plan section 64): none reads the environment (_NoCallerEnv would decline one that began to). A call whose file_path is
# not an absolute path is declined, because the daemon's working directory is not the caller's and the script would
# resolve the same string against its own.
_FILE_GATES = ("tree-yaml-validate-gate", "marker-placement-gate", "rule-vs-convention-gate")

# A gate that reads PROJECT_ROOT, and only that, from its environment (u21): it is handed the daemon's project root for a
# file under that root and declines a file outside it, since the script's own PROJECT_ROOT could then be another checkout.
# Any other name still raises, so a gate that starts to read one goes back to the script.
_ROOT_ENV_GATES = ("session-manifest-write-gate-hook",)

# A gate that also reads MIND_AGENT (u24): bash-path-resolution-hook. The agent is the envelope's. The gate's verdict on a write
# target outside the project root depends on this process's temp dir (_path_roots reads TMPDIR through tempfile), which only
# the calling process has, so a call with such a target is declined; a relative target or one under the root is judged here.
_BASH_PATH_GATES = ("bash-path-resolution-hook",)

# A gate that reads the bound agent's state files and no environment (u30): post-recovery-edit-gate resolves the agent from the
# payload's session id, takes its root from its own file's location, and appends an audit row when an override is accepted. A
# call is declined when its file is not an absolute path under the daemon's project root (the script's checkout may differ, and a
# relative path resolves against the caller's cwd), or when the proposed content carries the override token (the daemon would
# append the row and the script would then run again and append it twice).
_STATE_GATES = ("post-recovery-edit-gate",)
_OVERRIDE_TOKEN = "POST_RECOVERY_EDIT_OVERRIDE="

_GATE_HOOKS = ("embedded-block-extraction-gate", "gradle-tests-gate", "mutation-proof-hand-roll-gate",
               "silent-zero-gate", "trailing-echo-exit-gate") + _FILE_GATES + _ROOT_ENV_GATES + _BASH_PATH_GATES + _STATE_GATES


class _NeedsCallerEnv(Exception):
    """A gate judged in the daemon read the environment, which only the calling process has."""


class _NoCallerEnv(Mapping):
    """The environment handed to a gate judged here: any read raises, so the call is declined."""

    def __getitem__(self, key):
        raise _NeedsCallerEnv(key)

    def __iter__(self):
        raise _NeedsCallerEnv("the whole environment")

    def __len__(self):
        raise _NeedsCallerEnv("the whole environment")


class _ProjectRootEnv(_NoCallerEnv):
    """_NoCallerEnv that answers PROJECT_ROOT, the one name _ROOT_ENV_GATES read, and MIND_AGENT when it is given one."""

    def __init__(self, root: str, agent: Optional[str] = None):
        self._root = root
        self._agent = agent

    def __getitem__(self, key):
        if key == "PROJECT_ROOT":
            return self._root
        if key == "MIND_AGENT" and self._agent is not None:
            return self._agent
        raise _NeedsCallerEnv(key)

    def get(self, key, default=None):
        return self[key]


_gate_evaluators: Dict[str, Callable] = {}
_gate_modules: Dict[str, Any] = {}
_gate_load_lock = threading.Lock()


def _gate_evaluator(name: str) -> Callable:
    """evaluate() of core/scripts/<name>.py, loaded once (a hyphenated script name has no import statement)."""
    evaluate = _gate_evaluators.get(name)
    if evaluate is None:
        import hook_helpers                 # every served gate imports it; named here so the import-surface pin sees it
        with _gate_load_lock:
            evaluate = _gate_evaluators.get(name)
            if evaluate is None:
                path = Path(hook_helpers.__file__).with_name(name + ".py")
                spec = importlib.util.spec_from_file_location("_hook_gate_" + name.replace("-", "_"), path)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                _gate_modules[name] = module
                evaluate = _gate_evaluators[name] = module.evaluate
    return evaluate


def _names_a_relative_file(payload) -> bool:
    """True when the call's file_path is set and is not an absolute path (a non-dict tool_input names none)."""
    tool_input = payload.get("tool_input") if isinstance(payload, dict) else None
    if not isinstance(tool_input, dict):
        return False
    file_path = tool_input.get("file_path")
    if file_path is None or file_path == "":
        return False
    return not (isinstance(file_path, str) and os.path.isabs(file_path))


def _names_a_file_outside(payload, root: str) -> bool:
    """True when the call's file_path is an absolute str that is not under root (the script's checkout may differ)."""
    if not isinstance(payload, dict) or payload.get("tool_name") not in ("Write", "Edit", "MultiEdit"):
        return False                                 # the gate passes every other tool before it reads a path
    tool_input = payload.get("tool_input")
    file_path = tool_input.get("file_path") if isinstance(tool_input, dict) else None
    if not isinstance(file_path, str) or not os.path.isabs(file_path):
        return False
    # a Windows path carries backslashes and either case, and a ".." must not read as under the root
    base = os.path.normcase(os.path.normpath(root)).rstrip(os.sep) + os.sep
    return not os.path.normcase(os.path.normpath(file_path)).startswith(base)


def _bash_targets_leave_the_root(payload, root: str) -> bool:
    """True when a write target of the Bash command is not a plain relative path or a path under root. Such a target's verdict
    reads the temp dir of the process that runs the hook (tilde and variables resolve there too), so the script judges it.
    A command the gate's own parser cannot read is declined as well."""
    tool_input = payload.get("tool_input") if isinstance(payload, dict) else None
    cmd = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(cmd, str) or not cmd:
        return False
    _gate_evaluator("bash-path-resolution-hook")
    # extract_targets returns (targets, sources) since . A source of rm / mv / git mv feeds only the gate's
    # world-source ADVISORY, which compares normalized path strings with WORLD_PATH from the agent's local-paths.conf
    # and reads no temp dir, so this process judges it as the script does: only the targets are checked here.
    targets, _sources = _gate_modules["bash-path-resolution-hook"].extract_targets(cmd)
    for _verb, target in targets:
        if not isinstance(target, str) or "$" in target or target.startswith(("~", "\\")) or ":" in target[:3]:
            return True
        if target.startswith("/") and not target.startswith(root.rstrip("/") + "/"):
            return True
    return False


def _gate_pre_tool(name: str) -> Callable:
    def handler(ctx, env: dict) -> Optional[Result]:
        try:
            if name in _FILE_GATES and _names_a_relative_file(env["payload"]):
                return None
            if name in _STATE_GATES:
                if _names_a_relative_file(env["payload"]) or _OVERRIDE_TOKEN in json.dumps(env["payload"]):
                    return None
                if _names_a_file_outside(env["payload"], str(ctx.paths.project_root)):
                    return None
                return _gate_evaluator(name)(env["payload"], _NoCallerEnv())
            if name in _BASH_PATH_GATES:
                root = str(ctx.paths.project_root)
                if _bash_targets_leave_the_root(env["payload"], root):
                    return None
                return _gate_evaluator(name)(env["payload"], _ProjectRootEnv(root, env["agent"]))
            if name in _ROOT_ENV_GATES:
                root = str(ctx.paths.project_root)
                if _names_a_file_outside(env["payload"], root):
                    return None
                return _gate_evaluator(name)(env["payload"], _ProjectRootEnv(root))
            return _gate_evaluator(name)(env["payload"], _NoCallerEnv())
        except (Exception, SystemExit):     # a gate exits on a failed import; the script owns every failure
            return None
    return handler


# (hook_id, event) -> handler(ctx, envelope) -> Result, or None to decline this call
HOOKS: Dict[Tuple[str, str], Callable] = {
    ("presence-tick", "PreToolUse"): _presence_tick_pre_tool,
    ("presence-tick", "PostToolUse"): _presence_tick_post_tool,
    ("evolution-record", "PostToolUse"): _evolution_record_post_tool,
    ("context-reads-record", "PostToolUse"): _context_reads_record_post_tool,
    ("bash-edit-record", "PostToolUse"): _bash_edit_record_post_tool,
    ("lock-symmetry-lint", "PostToolUse"): _lock_symmetry_lint_post_tool,
    ("tree-sync-check", "PostToolUse"): _tree_sync_check_post_tool,
    **{(name, "PreToolUse"): _gate_pre_tool(name) for name in _GATE_HOOKS},
}


# --- passive RSS soak sampler ( u39) ------------------------------------------------------------------
#
# Outcome 4 owes the daemon's RSS slope over a soak. daemon-rss-census.py states its own blind spot: it sends one staged
# session and one target file, so it sees what a call retains and never what a handler keeps per distinct path or per
# session, and only production traffic varies those. This is the production half. The daemon's main loop calls soak_sample()
# every few seconds, and about every SOAK_EVERY_S seconds that appends one row to hook-eval-soak.jsonl in its runtime dir: its
# own pid, VmRSS and VmHWM in kB, the seconds since the sampler was enabled, and the calls this endpoint has answered since
# (every request, the 200s, the 409s, and the 200s per hook). The loop, not the request, takes the sample, so the file also
# holds the idle hours: rows with no calls between them are the contrast the census gets from its two control windows. The
# counts are cumulative for the process, so a row is read against the first row of its own pid. Nothing here judges: the
# slope is fitted from the rows, against the census's threshold, once the soak has run.
#
# Opt-in. enable_soak() is called by the daemon's __main__ and by nothing else, so a test or a stand-in server that imports
# this module never writes the live box's file with a pytest pid in it. Without /proc/self/status (Windows) no row is made.
# A sampler fault is never a hook fault, and never the daemon's: soak_sample() sits inside one except Exception. The row
# rate is bounded by the interval gate, about 100 kB a day, so the file has no cap.

SOAK_FILE = "hook-eval-soak.jsonl"
SOAK_EVERY_S = 300.0
SOAK_FIELDS = ("ts", "pid", "up_s", "rss_kb", "hwm_kb", "calls", "served", "declined", "by_hook")
_PROC_STATUS = "/proc/self/status"

_soak_lock = threading.Lock()
_soak_dir: Optional[Path] = None
_soak_clock: Callable[[], float] = time.monotonic      # a test advances this instead of waiting five minutes
_soak_t0 = 0.0
_soak_last = 0.0
_soak_calls = {"calls": 0, "served": 0, "declined": 0}
_soak_by_hook: Dict[str, int] = {}                     # keys are served hook ids only: at most len(HOOKS)


def _soak_row() -> Optional[dict]:
    """The row for this instant, or None where the kernel gives no VmRSS. Called with _soak_lock held."""
    rss = hwm = None
    try:
        with open(_PROC_STATUS, encoding="ascii", errors="replace") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    rss = int(line.split()[1])
                elif line.startswith("VmHWM:"):
                    hwm = int(line.split()[1])
    except (OSError, ValueError, IndexError):
        return None
    if rss is None:
        return None
    return {"ts": datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"), "pid": os.getpid(),
            "up_s": int(_soak_clock() - _soak_t0), "rss_kb": rss, "hwm_kb": hwm, **_soak_calls,
            "by_hook": dict(_soak_by_hook)}


def _soak_append(row: Optional[dict]) -> None:
    if row is None or _soak_dir is None:
        return
    try:
        fd = os.open(_soak_dir / SOAK_FILE, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o666)
        try:
            os.write(fd, (json.dumps(row, separators=(",", ":")) + "\n").encode("ascii"))
        finally:
            os.close(fd)
    except OSError:
        pass                                             # a row that cannot be written is a gap in the soak, never a failed hook


def enable_soak(directory: Path) -> None:
    """Sample into `directory` (the daemon's runtime dir) from now on, and write the first row at once: the pid's baseline."""
    global _soak_dir, _soak_t0, _soak_last
    with _soak_lock:
        _soak_calls.update(calls=0, served=0, declined=0)
        _soak_by_hook.clear()
        _soak_t0 = _soak_last = _soak_clock()
        _soak_dir = Path(directory)
        row = _soak_row()
    _soak_append(row)


def soak_sample() -> None:
    """Append the next row when SOAK_EVERY_S has passed since the last. The daemon's main loop calls this every few seconds."""
    global _soak_last
    if _soak_dir is None:
        return
    try:
        now = _soak_clock()
        with _soak_lock:
            if now - _soak_last < SOAK_EVERY_S:
                return
            _soak_last = now
            row = _soak_row()
        _soak_append(row)
    except Exception:
        pass


def _soak_note(kind: str, hook_id: str = "") -> None:
    """Count one request ("calls"), or one answer: "served" or "declined" for a hook id the HOOKS table holds."""
    if _soak_dir is None:
        return
    with _soak_lock:
        _soak_calls[kind] += 1
        if kind == "served":
            _soak_by_hook[hook_id] = _soak_by_hook.get(hook_id, 0) + 1


def _decision(exit_code: int, stdout: str) -> str:
    """"deny" for either way a hook refuses a call: exit 2, or a PreToolUse structured deny on stdout."""
    if exit_code == 2:
        return "deny"
    if stdout:
        try:
            if json.loads(stdout)["hookSpecificOutput"]["permissionDecision"] == "deny":
                return "deny"
        except (ValueError, KeyError, TypeError):
            pass
    return "pass"


def eval_hook(ctx) -> "Response":  # type: ignore[name-defined]
    from ..server import Response  # local import — avoids cycle at module load
    _soak_note("calls")
    if len(ctx.body) > MAX_ENVELOPE_BYTES:
        return _reject(413, "envelope_too_large",
                       f"envelope exceeds {MAX_ENVELOPE_BYTES} bytes")
    try:
        env = json.loads(ctx.body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return _reject(400, "malformed_envelope", "body is not valid JSON")
    if not isinstance(env, dict):
        return _reject(400, "malformed_envelope", "body is not a JSON object")
    bad = _bad_fields(env)
    if bad:
        return _reject(400, "malformed_envelope",
                       "missing or invalid envelope fields", bad)
    if ctx.headers.get("x-mind-agent", "") != env["agent"]:
        return _reject(400, "agent_header_mismatch",
                       "X-Mind-Agent must equal the envelope agent", ["agent"])
    payload = env["payload"]
    conflicts = []
    if payload.get("session_id") not in (None, env["sid"]):
        conflicts.append("payload.session_id")
    if payload.get("hook_event_name") not in (None, env["event"]):
        conflicts.append("payload.hook_event_name")
    if conflicts:
        return _reject(400, "envelope_conflict",
                       "payload disagrees with the envelope", conflicts)
    handler = HOOKS.get((env["hook_id"], env["event"]))
    if handler is None:
        return _reject(404, "hook_not_served",
                       f"{env['hook_id']} / {env['event']} is not served by the daemon")
    outcome = handler(ctx, env)
    if outcome is None:
        _soak_note("declined", env["hook_id"])
        return _reject(409, "needs_local_body",
                       f"{env['hook_id']} / {env['event']}: this call needs the local hook body")
    exit_code, stdout, stderr = outcome
    _soak_note("served", env["hook_id"])
    return Response.json({
        "ok": True,
        "hook_id": env["hook_id"],
        "event": env["event"],
        "decision": _decision(exit_code, stdout),
        "exit_code": exit_code,
        "stdout": stdout,
        "stderr": stderr,
    })


def register(routes) -> None:
    routes[("POST", "/v1/hooks/eval")] = eval_hook
