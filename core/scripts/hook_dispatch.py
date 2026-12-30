#!/usr/bin/env python3
"""One PreToolUse or PostToolUse slot that runs every registered hook for the tool call itself.

The hook-tax measurements (hook-tax-plan sections 24-27) show a live session slowing with the
NUMBER OF HOOK SLOTS the harness sees, not with the processes they start. This script is the one
slot: settings.json names it once per tool event, and it reads the real list from the registry
(hook_registry.py), selects the children whose matcher fires for the call, runs them, and answers
the harness with ONE result that folds theirs the way that harness would have folded them.

Two harness semantics, picked once per call (detect_semantics):

* parallel   -- Claude Code. Every matching hook starts together on the ORIGINAL input and none
                waits for another. A deny from any child wins over an ask over an allow, extra
                context is kept from all, the last rewrite in list order is used.
* sequential -- the Zak-Code harness. Children run in list order, each sees the previous one's
                rewrite, and the first block stops the chain. Its fold is ported from its
                HookManager.run / _run_shell / _parse_stdout and pinned against the real thing
                by test_hook_dispatcher.py.

Each child keeps its own exit-code contract, stdout and stderr contract and timeout. A child that
fails to start, times out or exits oddly is a warning, never a block (both harnesses). A registry
that cannot be read exits 1 with a message: no gate then runs, and that must be loud.

A child whose registry entry declares ``needles`` that the payload it would read lacks, or ``path_needles``
that its file_path lacks, is not started (hook_registry.can_fire): its wrapper would approve in silence
before doing anything.

A child whose entry declares ``min_interval_s`` is not started when the same session started it for the
same tool event less than that many seconds ago (throttled): for a recorder whose answer is always silent.

A child whose entry declares ``silent_when`` is not started when that named check says its own launcher would
exit 0 in silence for this call (passes_in_silence, hook_silent.py): the launcher's first lines, read in this
process instead of in a new one.

A child whose entry names an ``in_process`` answerer is asked about here first (child_result, hook_inprocess.py). Where the entry's
``answers_on`` names this kind of box, that answer is the child's and no process starts; elsewhere the child runs as ever and the two
answers are compared.

Usage (from settings.json): bash "$CLAUDE_PROJECT_DIR"/core/scripts/hook-dispatcher.sh pre|post
        py -3 core/scripts/hook_dispatch.py explain pre|post TOOL_NAME   # which children would run
Contract, design, known gaps: core/config/conventions/hook-dispatcher.md
"""

import json
import os
import re
import sys
import threading
import time

# hashlib and subprocess are imported by the functions that use them: a call that starts no child and stamps no
# throttle window pays for neither.

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import hook_registry  # noqa: E402

EVENT_OF = {"pre": "PreToolUse", "post": "PostToolUse"}

# What a hook with no timeout of its own gets. One table, in the registry, because the builder
# sizes the slot's timeout from it and a second copy would let the two disagree.
DEFAULT_TIMEOUT = hook_registry.DEFAULT_TIMEOUT

STDIN_TIMEOUT_S = 8.0
STDERR_REASON_CHARS = 4000  # the sequential harness's bound on a blocking hook's stderr
KNOWN_TOP_KEYS = {"hookSpecificOutput", "systemMessage", "decision", "reason", "continue", "stopReason",
                  "suppressOutput", "message", "arguments"}
DECISION_RANK = {"allow": 0, "ask": 1, "defer": 2, "deny": 3}  # Claude Code: deny > defer > ask > allow (lab-measured)

_LIVE = []  # children still running, for the termination handler
_STARTED = []  # the pid of every child this call has started, for the launch ledger (_count_launch)


class ChildResult:
    """What one child did: exit code and streams, or why it has none."""

    __slots__ = ("command", "code", "stdout", "stderr", "timed_out", "spawn_error", "timeout")

    def __init__(self, command, timeout):
        self.command = command
        self.code = None
        self.stdout = b""
        self.stderr = b""
        self.timed_out = False
        self.spawn_error = None
        self.timeout = timeout


# --------------------------------------------------------------------------- harness detection


# The names through which an environment can say which agent, session or path a hook child works with (_paths.sh, _paths.py).
PATH_ENV_NAMES = ("MIND_AGENT", "MIND_AGENT_DIR", "MIND_SID", "MIND_SESSION_ID", "MIND_WORLD", "MIND_META", "WORLD_PATH", "META_PATH",
                  "AGENT_WRITE_PATH")


def detect_semantics(environ, override=None):
    """'parallel' or 'sequential'. Same markers the other harness-aware scripts read: Claude Code
    exports CLAUDECODE to every hook, the Zak-Code harness exports ZAKCODE_SESSION. An explicit
    override wins; an unknown harness gets the deterministic one."""
    forced = (override or environ.get("HOOK_DISPATCHER_SEMANTICS") or "").strip().lower()
    if forced in ("parallel", "claude-code"):
        return "parallel"
    if forced in ("sequential", "zakcode"):
        return "sequential"
    if (environ.get("CLAUDECODE") or "").strip():
        return "parallel"
    return "sequential"


# --------------------------------------------------------------------------- running a child


def _kill_tree(proc):
    try:
        if os.name == "nt":
            import subprocess

            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        else:
            import signal

            os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass


def run_child(command, project_dir, payload, timeout, env):
    """Run one child command with ``payload`` on stdin; never raises."""
    import subprocess

    res = ChildResult(command, timeout)
    try:
        argv = hook_registry.command_argv(command, project_dir)
        if not argv:
            res.spawn_error = "empty command"
            return res
        kwargs = {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)} if os.name == "nt" \
            else {"start_new_session": True}
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=env, **kwargs)
    except (OSError, ValueError) as exc:
        res.spawn_error = str(exc)
        return res
    _LIVE.append(proc)
    _STARTED.append(proc.pid)
    try:
        res.stdout, res.stderr = proc.communicate(payload, timeout=timeout)
        res.code = proc.returncode
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        res.timed_out = True
        try:
            res.stdout, res.stderr = proc.communicate(timeout=2)
        except Exception:  # noqa: BLE001 -- a stuck pipe after the kill must not stall the dispatcher
            pass
    except Exception as exc:  # noqa: BLE001 -- a child failure is a warning, never a crash here
        _kill_tree(proc)
        res.spawn_error = "%s: %s" % (type(exc).__name__, exc)
    finally:
        if proc in _LIVE:
            _LIVE.remove(proc)
    return res


def child_result(spec, payload_bytes, project_dir, env, timeout, semantics, notes):
    """What one child contributes: the answer worked out in this process when its entry names an answerer whose word is used on this
    kind of box, else what the started child says. A child whose answerer declines, fails or overruns is started, and so is one that
    is only compared. Never raises; what went wrong here is appended to ``notes``."""
    ask = None
    if isinstance(spec, dict) and spec.get("in_process"):
        try:
            import hook_inprocess  # only a call that selects such a child pays for the import

            ask = hook_inprocess.Ask(spec, payload_bytes, project_dir, env, semantics, notes)
        except Exception as exc:  # noqa: BLE001 -- a failure to answer here starts the child
            notes.append({"command": spec["command"], "kind": "in-process-failed", "detail": type(exc).__name__})
    if ask is not None and ask.answers:
        res = ChildResult(spec["command"], timeout)
        res.code, res.stdout = 0, ask.take(notes)
        return res
    res = run_child(spec["command"], project_dir, payload_bytes, timeout, env)
    if ask is not None:
        try:
            ask.compare(res, notes)
        except Exception as exc:  # noqa: BLE001 -- the comparison is evidence; the child's answer stands
            notes.append({"command": spec["command"], "kind": "in-process-failed", "detail": "compare: %s" % type(exc).__name__})
    return res


# --------------------------------------------------------------------------- output parsing


def _text(raw):
    return (raw or b"").decode("utf-8", errors="replace").strip()


def stderr_reason(stderr):
    """A blocking child's stderr as the reason read by the model, bounded."""
    text = _text(stderr)
    if len(text) > STDERR_REASON_CHARS:
        text = text[:STDERR_REASON_CHARS].rstrip() + " ... [hook stderr truncated]"
    return text


def parse_stdout(stdout):
    """(message, rewritten input, deny, additional context) -- the sequential harness's reading
    of a child's stdout. Plain text is a message; a JSON object may carry ``message``,
    ``arguments`` or the Claude Code ``hookSpecificOutput`` shape."""
    text = _text(stdout)
    if not text:
        return "", None, False, ""
    try:
        doc = json.loads(text)
    except ValueError:
        return text, None, False, ""
    if not isinstance(doc, dict):
        return text, None, False, ""
    message = doc.get("message", "")
    message = message if isinstance(message, str) else ""
    args = doc.get("arguments")
    mutated = args if isinstance(args, dict) else None
    deny = False
    additional = ""
    hso = doc.get("hookSpecificOutput")
    if isinstance(hso, dict):
        updated = hso.get("updatedInput")
        if isinstance(updated, dict):
            mutated = updated
        deny = hso.get("permissionDecision") == "deny"
        reason = hso.get("permissionDecisionReason")
        if not message and isinstance(reason, str):
            message = reason
        extra = hso.get("additionalContext")
        if isinstance(extra, str):
            additional = extra
    return message, mutated, deny, additional


# --------------------------------------------------------------------------- sequential fold


def sequential_child(res):
    """(decision, message, rewritten input, additional context) of one child, the way the
    sequential harness reads it. decision is 'allow', 'warn' or 'block'."""
    if res.spawn_error is not None:
        return "warn", "hook failed to start: %s" % res.spawn_error, None, ""
    if res.timed_out:
        return "warn", "hook timed out after %ss" % float(res.timeout), None, ""
    message, mutated, deny, additional = parse_stdout(res.stdout)
    reason = message or stderr_reason(res.stderr)
    if deny or res.code == 2:
        return "block", reason or "blocked by hook", mutated, ""
    if res.code == 0:
        return "allow", message, mutated, additional
    return "warn", message or "hook exited with code %s" % res.code, mutated, ""


def _renormalize(tool_name, tool_input, cwd):
    """The sequential harness hands the next hook a relative file path made absolute against the
    workspace; a rewrite that came back relative is normalized the same way."""
    if tool_name in ("Read", "Write", "Edit") and cwd and isinstance(tool_input.get("file_path"), str):
        path = tool_input["file_path"]
        if path and not os.path.isabs(path):
            tool_input = dict(tool_input, file_path=os.path.normpath(os.path.join(cwd, path)))
    return tool_input


def run_sequential(event, payload, payload_bytes, children, project_dir, env, default_timeout):
    """(decision, messages, rewritten input or None, extras, anomalies) of the chain, run in list
    order. The rewrite reported is the last hook's own answer; the next child is handed it with a
    relative file path made absolute, as the sequential harness hands it."""
    decision, messages, extras = "allow", [], []
    rewritten = None
    anomalies = []
    for spec in children:
        # judged on what THIS child would read: an earlier rewrite included
        if not hook_registry.can_fire(spec, payload_bytes, tool_name=payload.get("tool_name")):
            continue
        if passes_in_silence(spec, payload_bytes, project_dir, env):  # the same payload: its launcher would exit 0 in silence
            continue
        timeout = float(spec["timeout"] if spec["timeout"] else default_timeout)
        res = child_result(spec, payload_bytes, project_dir, env, timeout, "sequential", anomalies)
        if res.spawn_error is not None or res.timed_out:
            anomalies.append({"command": spec["command"], "kind": "timeout" if res.timed_out else "spawn",
                              "detail": res.spawn_error or "%ss" % timeout})
        elif res.code not in (0, 2):
            anomalies.append({"command": spec["command"], "kind": "exit", "detail": "code %s" % res.code})
        dec, msg, mut, add = sequential_child(res)
        if msg:
            if dec == "block" and event == "PreToolUse":
                messages.insert(0, msg)
            else:
                messages.append(msg)
        if add:
            extras.append(add)
        if dec == "block":
            if event == "PreToolUse":
                decision = "block"
            elif decision == "allow":
                decision = "warn"
        elif dec == "warn" and decision == "allow":
            decision = "warn"
        if event == "PreToolUse" and isinstance(mut, dict):
            rewritten = dict(mut)
            handed = _renormalize(payload.get("tool_name"), rewritten, payload.get("cwd"))
            payload = dict(payload, tool_input=handed)
            payload_bytes = json.dumps(payload).encode("utf-8")
        if decision == "block":
            break
    return decision, messages, rewritten, extras, anomalies


def encode_sequential(event, decision, messages, rewritten, extras):
    """One stdout document whose reading by the sequential harness equals the folded chain."""
    message = "; ".join(m for m in messages if m)
    hso = {"hookEventName": event}
    doc = {}
    if decision == "block":
        hso["permissionDecision"] = "deny"
        hso["permissionDecisionReason"] = message or "blocked by hook"
    else:
        if message:
            doc["message"] = message
        if extras:
            hso["additionalContext"] = "\n".join(extras)
    if rewritten is not None:
        hso["updatedInput"] = rewritten
    if len(hso) > 1:
        doc["hookSpecificOutput"] = hso
    return doc


# --------------------------------------------------------------------------- parallel fold


def _script_name(command):
    """The script a child command runs, for messages: ``bash <dir>/x.sh args`` -> ``x.sh``."""
    parts = command.split()
    # a quoted word is the path inside the quotes, as command_argv reads it
    return os.path.basename(parts[1].strip("'\"")) if len(parts) > 1 else command


def child_notice(res):
    """The one line shown to the user for a child that failed without blocking."""
    name = _script_name(res.command)
    if res.spawn_error is not None:
        return "hook %s failed to start: %s" % (name, res.spawn_error)
    if res.timed_out:
        return "hook %s timed out after %ss" % (name, float(res.timeout))
    lines = _text(res.stderr).splitlines()
    return "hook %s exited with code %s%s" % (name, res.code, ": " + lines[-1][:200] if lines else "")


_JSON_TYPE = {bool: "boolean", int: "number", float: "number", str: "string", list: "array", dict: "object", type(None): "null"}
_TOP_TYPES = (("continue", bool), ("suppressOutput", bool), ("stopReason", str), ("reason", str), ("systemMessage", str),
              ("terminalSequence", str))
_SPECIFIC_TYPES = (("permissionDecisionReason", str), ("additionalContext", str), ("updatedInput", dict))
_PRE_DECISIONS = ("allow", "deny", "ask", "defer")


def _json_type(value):
    return _JSON_TYPE.get(type(value), "unknown")


def answer_error(doc, event):
    """Why Claude Code refuses this stdout document (it validates the whole answer against its published schema and
    drops ALL of it on one violation, measured in the Claude Code lab), or None. Only what the lab measured or the
    CLI's printed schema states is checked. A JSON null is a violation like any wrong type, and an unknown extra
    key is not (both measured): refusing less than Claude Code would make a dead answer live, refusing more
    would lose a gate."""
    for key, want in _TOP_TYPES:
        if key in doc and not isinstance(doc[key], want):
            return "%s: expected %s, received %s" % (key, _JSON_TYPE[want], _json_type(doc[key]))
    if "decision" in doc and doc["decision"] not in ("approve", "block"):
        return 'decision: Invalid option: expected one of "approve"|"block"'
    if "hookSpecificOutput" not in doc:
        return None
    hso = doc["hookSpecificOutput"]
    if not isinstance(hso, dict):
        return "hookSpecificOutput: expected object, received %s" % _json_type(hso)
    named = hso.get("hookEventName")
    if not isinstance(named, str):
        return 'hookSpecificOutput is missing required field "hookEventName"'
    if named != event:
        return "Hook returned incorrect event name: expected '%s' but got '%s'" % (event, named)
    for key, want in _SPECIFIC_TYPES:
        if key in hso and not isinstance(hso[key], want):
            return "hookSpecificOutput.%s: expected %s, received %s" % (key, _JSON_TYPE[want], _json_type(hso[key]))
    if event == "PreToolUse" and "permissionDecision" in hso and hso["permissionDecision"] not in _PRE_DECISIONS:
        return 'hookSpecificOutput.permissionDecision: Invalid option: expected one of "allow"|"deny"|"ask"|"defer"'
    return None


def parallel_child(res, event):
    """What one child contributes under Claude Code's reading: exit 0 -> its JSON, exit 2 -> a
    blocking error carrying stderr, anything else -> a notice for the user and no decision."""
    out = {"decision": None, "reason": None, "updated": None, "extras": [], "system": None,
           "block": None, "stop": None, "unknown": [], "anomaly": None}
    if res.spawn_error is not None or res.timed_out or res.code not in (0, 2):
        # Claude Code shows the user a non-blocking error here, but says nothing about a failed exit that wrote nothing
        # to stderr (measured); the anomaly log still records it
        if res.spawn_error is not None or res.timed_out or _text(res.stderr):
            out["system"] = child_notice(res)
        return out
    if res.code == 2:
        out["decision"] = "deny" if event == "PreToolUse" else None
        # Claude Code words a blocking exit as "[<command as written>]: <stderr>" ("No stderr output" when empty)
        out["block"] = "[%s]: %s" % (res.command, stderr_reason(res.stderr) or "No stderr output")
        out["reason"] = out["block"]
        return out
    text = _text(res.stdout)
    if not text:
        return out
    try:
        doc = json.loads(text)
    except ValueError:
        return out  # plain stdout of a tool-event hook is not read by Claude Code
    if not isinstance(doc, dict):
        return out
    out["unknown"] = sorted(k for k in doc if k not in KNOWN_TOP_KEYS)
    error = answer_error(doc, event)
    if error:  # Claude Code drops the whole answer and tells the user
        out["anomaly"] = ("invalid-answer", error)
        out["system"] = "hook %s failed to run: %s" % (_script_name(res.command), error)
        return out
    hso = doc.get("hookSpecificOutput")
    hso = hso if isinstance(hso, dict) else {}
    decision = hso.get("permissionDecision")
    reason = hso.get("permissionDecisionReason")
    legacy = doc.get("decision")
    if decision is None and legacy in ("approve", "block"):
        decision = "allow" if legacy == "approve" else "deny"
        reason = reason if isinstance(reason, str) else doc.get("reason")
    if event == "PreToolUse" and decision in DECISION_RANK:
        out["decision"] = decision
        out["reason"] = reason if isinstance(reason, str) else None
    if event == "PostToolUse" and legacy == "block":
        out["block"] = doc.get("reason") if isinstance(doc.get("reason"), str) else "blocked by hook"
    updated = hso.get("updatedInput")
    if event == "PreToolUse" and isinstance(updated, dict):
        out["updated"] = updated
    extra = hso.get("additionalContext")
    if isinstance(extra, str) and extra:
        out["extras"].append(extra)
    system = doc.get("systemMessage")
    if isinstance(system, str) and system:
        out["system"] = system
    if doc.get("continue") is False:
        out["stop"] = doc.get("stopReason") if isinstance(doc.get("stopReason"), str) else ""
    return out


def merge_parallel(event, parts):
    """Fold the children's contributions, in list order, the way Claude Code folds them: the
    strongest decision wins (deny > ask > allow), reasons of the winning decision are kept, the
    last rewrite wins, extra context and system messages are kept in order."""
    merged = {"decision": None, "reasons": [], "updated": None, "extras": [], "system": [],
              "block": [], "stop": None}
    rank = -1
    for part in parts:
        if part["decision"] is not None:
            r = DECISION_RANK[part["decision"]]
            if r > rank:
                rank, merged["decision"], merged["reasons"] = r, part["decision"], []
            if r == rank and part["reason"]:
                merged["reasons"].append(part["reason"])
        if part["updated"] is not None:
            merged["updated"] = part["updated"]
        merged["extras"].extend(part["extras"])
        if part["system"]:
            merged["system"].append(part["system"])
        if part["block"]:
            merged["block"].append(part["block"])
        if part["stop"] is not None and merged["stop"] is None:
            merged["stop"] = part["stop"]
    return merged


def encode_parallel(event, merged):
    hso = {"hookEventName": event}
    doc = {}
    if merged["decision"] is not None:
        hso["permissionDecision"] = merged["decision"]
        if merged["reasons"]:
            hso["permissionDecisionReason"] = "\n".join(merged["reasons"])
    if merged["updated"] is not None:
        hso["updatedInput"] = merged["updated"]
    if merged["extras"]:
        hso["additionalContext"] = "\n".join(merged["extras"])
    if len(hso) > 1:
        doc["hookSpecificOutput"] = hso
    if merged["system"]:
        doc["systemMessage"] = "\n".join(merged["system"])
    if event == "PostToolUse" and merged["block"]:
        doc["decision"] = "block"
        doc["reason"] = "\n".join(merged["block"])
    if merged["stop"] is not None:
        doc["continue"] = False
        doc["stopReason"] = merged["stop"]
    return doc


def run_parallel(event, payload_bytes, children, project_dir, env, default_timeout, tool_name=None):
    children = [spec for spec in children if hook_registry.can_fire(spec, payload_bytes, tool_name=tool_name)
                and not passes_in_silence(spec, payload_bytes, project_dir, env)]  # every child reads the original payload
    results = [None] * len(children)
    anomalies = []

    def work(i, spec):
        timeout = float(spec["timeout"] if spec["timeout"] else default_timeout)
        results[i] = child_result(spec, payload_bytes, project_dir, env, timeout, "parallel", anomalies)

    threads = [threading.Thread(target=work, args=(i, spec), daemon=True) for i, spec in enumerate(children)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    parts = [parallel_child(res, event) for res in results]
    for res, part in zip(results, parts):
        if res.spawn_error is not None or res.timed_out:
            anomalies.append({"command": res.command, "kind": "timeout" if res.timed_out else "spawn",
                              "detail": res.spawn_error or "%ss" % res.timeout})
        elif res.code not in (0, 2):
            anomalies.append({"command": res.command, "kind": "exit", "detail": "code %s" % res.code})
        if part["unknown"]:
            anomalies.append({"command": res.command, "kind": "unmodelled-keys", "detail": ",".join(part["unknown"])})
        if part["anomaly"]:
            anomalies.append({"command": res.command, "kind": part["anomaly"][0], "detail": part["anomaly"][1]})
    updates = [p["updated"] for p in parts if p["updated"] is not None]
    if len({json.dumps(u, sort_keys=True) for u in updates}) > 1:
        anomalies.append({"command": "*", "kind": "conflicting-updatedInput", "detail": "%d rewrites, last in list order used" % len(updates)})
    stderr = b"".join(("[%s] " % _script_name(res.command)).encode() + res.stderr.rstrip() + b"\n"
                      for res in results if res.stderr and res.code != 2 and res.stderr.strip())
    return merge_parallel(event, parts), anomalies, stderr


# --------------------------------------------------------------------------- throttle


THROTTLE_KEEP_S = 86400.0  # a stamp no call has touched for a day is removed when the next new stamp is made
_SAFE_NAME = re.compile(r"[A-Za-z0-9_-]{1,128}")


def passes_in_silence(spec, payload_bytes, project_dir, env):
    """True when the child's entry names a ``silent_when`` check and that check says the child's own launcher would exit 0
    with no output for this call, read from the payload and the environment the child would be handed. hook_silent is
    imported only by a call that selects such a child. Anything that cannot be decided, an error included, says False:
    the child runs."""
    if not isinstance(spec, dict) or not spec.get("silent_when"):
        return False
    try:
        import hook_silent  # only a call that selects such a child pays for the import
        return hook_silent.passes_in_silence(spec, payload_bytes, project_dir, env) is True
    except Exception:  # noqa: BLE001 -- a failure to decide runs the child
        return False


def throttle_window(spec):
    """A child's ``min_interval_s`` in seconds, or None when there is none to apply: absent, not a positive finite number,
    or set on a child that declares needles, path needles or a ``silent_when`` check. Only a recorder whose answer is always silent may be left out
    by the clock; a gate is judged on every call, so the key is ignored there and the child runs."""
    if not isinstance(spec, dict) or "needles" in spec or "path_needles" in spec or "silent_when" in spec:
        return None
    value = spec.get("min_interval_s")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value < float("inf"):
        return None
    return float(value)


def _prune_stamps(folder, now):
    """Remove the stamps no call has touched for THROTTLE_KEEP_S. Best effort: one that cannot be read or removed stays."""
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                try:
                    if entry.is_file(follow_symlinks=False) and now - entry.stat(follow_symlinks=False).st_mtime > THROTTLE_KEEP_S:
                        os.remove(entry.path)
                except OSError:
                    pass
    except OSError:
        pass


def throttled(spec, event, payload, project_dir, now=None):
    """True when this session started this child for this event less than its ``min_interval_s`` ago: the dispatcher
    then does not start it. Otherwise the start is stamped first (so a slow or failing child cannot re-fire on every
    call) and the answer is False. One stamp per session, event and command, under core/logs/hook-throttle, so one
    session's calls never hold back another's. Anything this cannot decide says False and the child runs: no window, no
    session id or one that is not a plain name, no core/logs folder, a stamp it cannot read or write. A stamp dated in the
    future (the clock stepped back) is re-anchored and the child runs (guard-1529)."""
    window = throttle_window(spec)
    if window is None:
        return False
    try:
        sid = payload.get("session_id") if isinstance(payload, dict) else None
        if not isinstance(sid, str) or not _SAFE_NAME.fullmatch(sid):
            return False
        logs = os.path.join(project_dir, "core", "logs")
        if not os.path.isdir(logs):
            return False
        folder = os.path.join(logs, "hook-throttle")
        import hashlib

        script = re.sub(r"[^A-Za-z0-9_.-]", "_", _script_name(spec["command"]))[:60]
        digest = hashlib.sha1(spec["command"].encode("utf-8")).hexdigest()[:10]
        stamp = os.path.join(folder, "%s.%s.%s.%s" % (sid, event, script, digest))
        now = time.time() if now is None else now
        try:
            age = now - os.stat(stamp).st_mtime
        except FileNotFoundError:
            os.makedirs(folder, exist_ok=True)
            _prune_stamps(folder, now)
        else:
            if 0 <= age < window:
                return True
        with open(stamp, "a"):
            pass
        os.utime(stamp, (now, now))
        return False
    except Exception:  # noqa: BLE001 -- a throttle that cannot decide runs the child
        return False


SCRIPT_TOOL = "REPL"     # the tool of a harness that runs its tools from scripts: each command of a script is a call of its own
WAIT_TOOLS = ("Poll",)   # a wait for those scripts: never a step


def _script_stamp(payload, project_dir):
    """The file that says a session runs its tools from scripts, or None for a call that cannot name one: no session id, one
    that is not a plain name, or no core/logs folder."""
    sid = payload.get("session_id") if isinstance(payload, dict) else None
    if not isinstance(sid, str) or not _SAFE_NAME.fullmatch(sid):
        return None
    logs = os.path.join(project_dir, "core", "logs")
    if not os.path.isdir(logs):
        return None
    return os.path.join(logs, "hook-scripted", sid)


def mark_scripted(payload, tool_name, project_dir, now=None):
    """Leave, or refresh, the stamp of a session whose call is the script tool itself. dispatch() calls this for every call
    before it chooses children, so the stamp of a session's first script is there at its pre call, ahead of the script's first
    command. A stamp no script has touched for THROTTLE_KEEP_S is removed when the next new one is made. It never raises."""
    if tool_name != SCRIPT_TOOL:
        return
    try:
        stamp = _script_stamp(payload, project_dir)
        if stamp is None:
            return
        now = time.time() if now is None else now
        if not os.path.isfile(stamp):
            os.makedirs(os.path.dirname(stamp), exist_ok=True)
            _prune_stamps(os.path.dirname(stamp), now)
        with open(stamp, "a"):
            pass
        os.utime(stamp, (now, now))
    except Exception:  # noqa: BLE001 -- a stamp that cannot be made leaves the session counted as before
        pass


def off_step(spec, payload, tool_name, project_dir, now=None):
    """Whether a child that declares ``"per_step": true`` is left out of this call because the call is no step of its session.

    A harness that runs its tools from scripts reports every command of a script as a call of its own, so a child that counts
    calls counts commands there (2026-12-19, g-306-795: the zero-retrieval pulse, set to speak after 15 calls, spoke on nearly
    every script, twice within three scripts of two real retrievals). For such a session the script is the step: a SCRIPT_TOOL
    call starts the child and leaves core/logs/hook-scripted/<session> (mark_scripted), and while that stamp is there no other
    call of the session starts it. A WAIT_TOOLS call never does. A session that has made no script call is not held back at all.
    Anything this cannot decide says False and the child runs: no key, no session id or one that is not a plain name, no
    core/logs folder, a stamp it cannot read or write. The key is ignored on a child that declares needles, path needles or a
    ``silent_when`` check, as min_interval_s is (throttle_window): a gate is judged on every call."""
    if not isinstance(spec, dict) or spec.get("per_step") is not True:
        return False
    if "needles" in spec or "path_needles" in spec or "silent_when" in spec:
        return False
    if tool_name in WAIT_TOOLS:
        return True
    try:
        if tool_name == SCRIPT_TOOL:
            mark_scripted(payload, tool_name, project_dir, now)
            return False
        stamp = _script_stamp(payload, project_dir)
        return stamp is not None and os.path.isfile(stamp)
    except Exception:  # noqa: BLE001 -- a filter that cannot decide runs the child
        return False


# --------------------------------------------------------------------------- orchestration


def _rule_read(tool_name, payload, project_dir):
    """The rule a Read call opened: the file name without `.md` when its path is <project dir>/.claude/rules/<name>.md, else None.
    The tool's ledger entry says a call was a Read and not which file it opened, and a rule the harness loads into the context is
    no tool call at all, so this counts the explicit Reads and nothing else. Only the project's own rules count (a product repo has
    rule files of its own, and the same name there is another rule), and only a plain lower-case name, because it becomes a file name."""
    tool_input = payload.get("tool_input")
    path = tool_input.get("file_path") if tool_name == "Read" and isinstance(tool_input, dict) else None
    if not isinstance(path, str) or not path:
        return None
    cwd = payload.get("cwd")
    if not os.path.isabs(path) and isinstance(cwd, str) and cwd:
        path = os.path.join(cwd, path)
    folder, base = os.path.split(os.path.normpath(path))
    if os.path.normcase(folder) != os.path.normcase(os.path.normpath(os.path.join(project_dir, ".claude", "rules"))):
        return None
    name, ext = os.path.splitext(os.path.normcase(base))
    if ext != ".md" or not 0 < len(name) <= 80 or not name[0].isalnum():
        return None
    return name if all(c.isascii() and (c.islower() or c.isdigit() or c in "-_") for c in name) else None


def dispatch(event_key, payload_bytes, registry, environ, semantics=None, launched=None):
    """(exit code, stdout bytes, stderr bytes, anomalies) for one tool call. When `launched` is a dict it receives
    `tool` (the call's tool name) and `n` (how many children the call started) once the call has a tool name, and `rule`
    (the rule file's name) when this is the post call of a Read of one of the project's rule files (_rule_read): what _note
    writes into the launch ledger. A call without a tool name leaves it empty and counts nowhere."""
    event = EVENT_OF[event_key]
    try:
        payload = json.loads(payload_bytes)
    except ValueError:
        return 0, b"", b"", [{"command": "*", "kind": "payload-not-json", "detail": ""}]
    tool_name = payload.get("tool_name") if isinstance(payload, dict) else None
    if not isinstance(tool_name, str):
        return 0, b"", b"", [{"command": "*", "kind": "payload-without-tool-name", "detail": ""}]
    project_dir = environ.get("CLAUDE_PROJECT_DIR") or os.path.dirname(os.path.dirname(_HERE))
    if launched is not None:
        launched["tool"], launched["n"] = tool_name, 0
        rule = _rule_read(tool_name, payload, project_dir) if event_key == "post" else None
        if rule:
            launched["rule"] = rule
    semantics = semantics or detect_semantics(environ)
    children = hook_registry.select_children(registry, event, tool_name, aliases=(semantics == "sequential"))
    project_dir = environ.get("CLAUDE_PROJECT_DIR") or os.path.dirname(os.path.dirname(_HERE))
    mark_scripted(payload, tool_name, project_dir)
    children = [spec for spec in children
                if not off_step(spec, payload, tool_name, project_dir) and not throttled(spec, event, payload, project_dir)]
    if not children:
        return 0, b"", b"", []
    env = dict(environ)
    env.setdefault("CLAUDE_PROJECT_DIR", project_dir)
    # run_child writes the payload and closes the pipe, so every child's stdin ends there. Hooks that cannot bound a pipe read
    # on Windows read to EOF when they see this (stop-signal-relay.sh, iteration-close-reminder.sh; ).
    env["HOOK_DISPATCHER_STDIN_EOF"] = "1"
    # Nothing in this process's environment names an agent, a session or a path: every child then works those out from files
    # alone, so a child may leave a memo of what it resolved and an answerer here may trust one (_context_reads_fast.py).
    if any(environ.get(name) for name in PATH_ENV_NAMES):
        env.pop("HOOK_PATHS_FROM_FILES", None)
    else:
        env["HOOK_PATHS_FROM_FILES"] = "1"
    default_timeout = DEFAULT_TIMEOUT[semantics]
    del _STARTED[:]
    if semantics == "parallel":
        merged, anomalies, stderr = run_parallel(event, payload_bytes, children, project_dir, env, default_timeout, tool_name=tool_name)
        doc = encode_parallel(event, merged)
    else:
        decision, messages, rewritten, extras, anomalies = run_sequential(
            event, payload, payload_bytes, children, project_dir, env, default_timeout)
        doc = encode_sequential(event, decision, messages, rewritten, extras)
        stderr = b""
    if launched is not None:
        launched["n"] = len(_STARTED)
    stdout = json.dumps(doc).encode("utf-8") if doc else b""
    return 0, stdout, stderr, anomalies


def _read_stdin(timeout):
    box = {"data": b"", "done": False}

    def reader():
        try:
            box["data"] = sys.stdin.buffer.read()
        except Exception:  # noqa: BLE001
            pass
        finally:
            box["done"] = True

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    t.join(timeout)
    return box["data"] if box["done"] else None


def _count_launch(logs, event_key, tool, n):
    """The launch ledger: one byte appended to core/logs/hook-launches/<day>/<event>.<n>.<tool>. The file name is the key
    and its size is the count, so `ls -l` reads it and nothing parses a line: the size is how many calls of that event
    and tool started n children. The anomaly log names the children that gave no verdict and says nothing of the ones
    that did, so this is the only record of how many started (g-115-13874). A tool name is cut to a safe file name.
    Two more shapes share the ledger and the day folder: `<Event>.1.<script>`, one byte per firing of a session-level hook script,
    written from bash by _hook_launch_count.sh, and `rule.1.<name>`, one byte per Read of a rule file (_rule_read), written here."""
    name = "".join(c if c.isascii() and (c.isalnum() or c in "_-") else "_" for c in tool)[:80] or "_"
    folder = os.path.join(logs, "hook-launches", time.strftime("%Y-%m-%d"))
    path = os.path.join(folder, "%s.%d.%s" % (event_key, n, name))
    try:
        fh = open(path, "ab")
    except FileNotFoundError:
        os.makedirs(folder, exist_ok=True)
        fh = open(path, "ab")
    with fh:
        fh.write(b".")


def _note(environ, event_key, anomalies, launched=None):
    """Sentinel, anomaly log and launch ledger. Best effort: a hook that cannot log must still answer."""
    try:
        root = environ.get("CLAUDE_PROJECT_DIR") or os.path.dirname(os.path.dirname(_HERE))
        logs = os.path.join(root, "core", "logs")
        if not os.path.isdir(logs):
            return
        fires = os.path.join(logs, "hook-fires")
        if os.path.isdir(fires):
            with open(os.path.join(fires, "hook-dispatcher-" + event_key), "a"):
                os.utime(os.path.join(fires, "hook-dispatcher-" + event_key), None)
        if anomalies:
            with open(os.path.join(logs, "hook-dispatcher.jsonl"), "a", encoding="utf-8") as fh:
                for a in anomalies:
                    fh.write(json.dumps(dict(a, ts=time.strftime("%Y-%m-%dT%H:%M:%S"), event=event_key,
                                             sid=environ.get("MIND_SID"), pid=os.getpid())) + "\n")
        if launched and "tool" in launched:  # last, so a ledger that cannot be written never costs a row
            _count_launch(logs, event_key, launched["tool"], launched["n"])
            if launched.get("rule"):  # a Read of a rule file: an entry of its own beside the tool's, which stays as it was
                _count_launch(logs, "rule", launched["rule"], 1)
    except Exception:  # noqa: BLE001
        pass


PYTHON_NOTE = "hook-dispatcher-python"  # in core/logs: "<epoch seconds>\t<absolute interpreter path>\n", read by hook-dispatcher.sh


def _write_python_note(logs, exe, now):
    """Write the note into ``logs`` and say True. False, and no note, for a path hook-dispatcher.sh would refuse (not a
    drive path, or one holding a tab or a line end) and for a folder that is not there."""
    exe = (exe or "").replace("\\", "/")
    if not (exe[:1].isalpha() and exe[1:3] == ":/" and len(exe) > 3) or any(c in exe for c in "\t\r\n") or not os.path.isdir(logs):
        return False
    path = os.path.join(logs, PYTHON_NOTE)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("%d\t%s\n" % (int(now), exe))
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return True


def note_interpreter():
    """Note the time and this interpreter's absolute path in core/logs/hook-dispatcher-python, where hook-dispatcher.sh
    reads them and starts that interpreter itself instead of through the ``py`` launcher. Only a start that came through
    the launcher calls this (hook-dispatch-entry.py, which hook-dispatcher.sh tells to on Windows alone), so the path is
    resolved afresh once the note is a day old. Best effort and silent: with no note the launcher runs, as it did before
    there was one."""
    try:
        _write_python_note(os.path.join(os.path.dirname(_HERE), "logs"), sys.executable, time.time())
    except Exception:  # noqa: BLE001 -- a note that cannot be written costs the launcher hop and nothing else
        pass


def _terminate_children(*_):
    for proc in list(_LIVE):
        _kill_tree(proc)
    os._exit(143)


def main(argv=None, environ=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    environ = os.environ if environ is None else environ
    if argv[:1] == ["explain"] and len(argv) == 3 and argv[1] in EVENT_OF:
        registry = hook_registry.load_json(hook_registry.registry_path(environ))
        semantics = detect_semantics(environ)
        rows = hook_registry.select_children(registry, EVENT_OF[argv[1]], argv[2], aliases=(semantics == "sequential"))
        print(json.dumps({"semantics": semantics, "children": rows}, indent=1))
        return 0
    if len(argv) != 1 or argv[0] not in EVENT_OF:
        sys.stderr.write("usage: hook_dispatch.py pre|post   (or: explain pre|post TOOL_NAME)\n")
        return 1
    event_key = argv[0]
    try:
        import signal

        signal.signal(signal.SIGTERM, _terminate_children)
    except (ImportError, ValueError, OSError):
        pass
    payload_bytes = _read_stdin(STDIN_TIMEOUT_S)
    if payload_bytes is None:
        sys.stderr.write("hook-dispatcher: stdin did not reach EOF within %.0fs -- running no hook for this call\n" % STDIN_TIMEOUT_S)
        _note(environ, event_key, [{"command": "*", "kind": "stdin-no-eof", "detail": "%ss" % STDIN_TIMEOUT_S}])
        return 0
    path = hook_registry.registry_path(environ)
    try:
        registry = hook_registry.load_json(path)
    except (OSError, ValueError) as exc:
        sys.stderr.write("hook-dispatcher: cannot read the hook registry %s (%s) -- NO hook ran for this call\n" % (path, exc))
        _note(environ, event_key, [{"command": "*", "kind": "registry-unreadable", "detail": str(exc)[:200]}])
        return 1
    launched = {}
    try:
        code, stdout, stderr, anomalies = dispatch(event_key, payload_bytes, registry, environ, launched=launched)
    except Exception as exc:  # noqa: BLE001 -- a dispatcher bug must not wedge the harness; it must be loud
        sys.stderr.write("hook-dispatcher: internal error %s: %s -- NO hook result for this call\n" % (type(exc).__name__, exc))
        _note(environ, event_key, [{"command": "*", "kind": "internal-error", "detail": "%s: %s" % (type(exc).__name__, exc)}])
        return 1
    _note(environ, event_key, anomalies, launched)
    if stderr:
        os.write(2, stderr)
    if stdout:
        os.write(1, stdout)
    return code


if __name__ == "__main__":
    sys.exit(main())
