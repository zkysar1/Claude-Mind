"""POST /v1/hooks/eval — serve one ADVISORY hook call from the daemon ().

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
The silent pass is the common case. Its exact bytes are pinned by a test so a
bash wrapper can recognise it with a substring match and no JSON parser.

SERVED (hook_id, event) PAIRS are the keys of HOOKS. Anything else is 404
hook_not_served, which the wrapper treats as "run the original body".

A served pair may still DECLINE one call: its handler returns None and the answer is
409 needs_local_body. Same fall-through as a 404, scoped to one call instead of the
pair. A handler declines when answering would mean re-implementing the script's real
work: evolution-record serves only a call with no sidecar to finalize (a no-op), and
presence-tick only a call it can record the way the script does.

presence-tick on PostToolUse is the one served pair that WRITES. presence-tick.sh forces
STORAGE_BACKEND=local for its append (g-115-8533) because the presence store and the
changelog are machine-local, while this daemon inherits the box's backend. The handler
therefore does the script's writes with LocalBackend's lock and append, never through
get_backend(), and declines (409) any call whose locks are not free within a quarter second.
"""
from __future__ import annotations

import contextlib
import datetime
import hashlib
import json
import re
import threading
import time
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple

from ..agent_paths import assert_not_cruft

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
# goal_id is the agent's team-state row, its seq the next number in a counter file, and it is appended to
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
# on every tool call of every Body. The answer is a function of those two files, so it is kept while neither
# changes (inode, size and mtime_ns of each) and for at most the TTL, as a bound on a rewrite that left all
# three unchanged. On a miss it is computed by read_agent_row itself, the function the script calls.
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


def _presence_goal_id(world: Path, agent: str) -> str:
    """Step 4 of presence-tick.py: the goal_id on the agent's team-state row, "" when there is none."""
    import _team_state
    core = world / "team-state.yaml"
    try:
        sig = (_file_sig(_team_state.row_path(world, agent)), _file_sig(core))
    except ValueError:                      # read_agent_row answers {} for a name that has no row path
        return ""
    key, now = (str(world), agent), time.monotonic()
    hit = _goal_ids.get(key)
    if hit is not None and hit[0] == sig and now - hit[1] < _GOAL_ID_TTL_S:
        return hit[2]
    try:
        status = _team_state.read_agent_row(world, agent, core_path=core) or {}
        goal_id = (status.get("in_flight") or {}).get("goal_id", "") or ""
    except Exception:                       # the script's own fail-open: no goal_id is not a lost record
        return ""
    with _goal_ids_lock:
        if key not in _goal_ids and len(_goal_ids) >= _GOAL_ID_CAP:
            _goal_ids.pop(next(iter(_goal_ids)))
        _goal_ids[key] = (sig, now, goal_id)
    return goal_id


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
    from _fileops import _note_changelog_drop
    base = world.resolve()
    changelog = base / "changelog.jsonl"
    try:
        rel = str(file_path.resolve().relative_to(base))
    except ValueError:
        rel = str(file_path)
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
    goal_id = _presence_goal_id(world, agent)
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


# (hook_id, event) -> handler(ctx, envelope) -> Result, or None to decline this call
HOOKS: Dict[Tuple[str, str], Callable] = {
    ("presence-tick", "PreToolUse"): _presence_tick_pre_tool,
    ("presence-tick", "PostToolUse"): _presence_tick_post_tool,
    ("evolution-record", "PostToolUse"): _evolution_record_post_tool,
}


def eval_hook(ctx) -> "Response":  # type: ignore[name-defined]
    from ..server import Response  # local import — avoids cycle at module load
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
        return _reject(409, "needs_local_body",
                       f"{env['hook_id']} / {env['event']}: this call needs the local hook body")
    exit_code, stdout, stderr = outcome
    return Response.json({
        "ok": True,
        "hook_id": env["hook_id"],
        "event": env["event"],
        "decision": "deny" if exit_code == 2 else "pass",
        "exit_code": exit_code,
        "stdout": stdout,
        "stderr": stderr,
    })


def register(routes) -> None:
    routes[("POST", "/v1/hooks/eval")] = eval_hook
