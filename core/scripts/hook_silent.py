#!/usr/bin/env python3
# IRREDUCIBLY LOCAL -- per-tool-call hook hot path: the dispatcher imports this under python -S. Standard library only;
# never import _paths here (it needs yaml and writes a warning when no agent is bound), never add a remote hop.
"""Hook dispatcher: leave out a child whose own launcher would exit 0 in silence.

A registry entry may carry ``"silent_when": "<check>"``. Each check below is the first lines of one launcher, read in
the dispatcher's process: the cheap exit the launcher takes before it sources the path helpers or starts python. When
the check says the launcher would take that exit for this call, the dispatcher does not start the child. Where starting
a process is slow, that start is the whole cost of a child that had nothing to say.

What a check may say:
  - True ONLY when the launcher beside it in PREDICATES would exit 0 with nothing on stdout, for this payload and the
    files as they are now. Anything it cannot decide says False and the child runs: an odd payload, a file it cannot
    read, an error.
  - It only reads. It writes nothing, starts no process and imports nothing outside the standard library.
  - It answers for one exact command string. The same script with an argument is another command and always runs.
  - Where it reads less exactly than the launcher, it leans toward running the child.

What a child left out does not do: touch its ``core/logs/hook-fires/<name>`` file. ``needles`` and ``min_interval_s``
leave that out too.

A launcher's cheap exit and its check change together. test_hook_dispatch_silent.py runs each real launcher beside its
check and fails when the check leaves out a call the launcher would have answered.
"""
import os
import re

import hook_registry

# Inlined copies of the agent-dir constants (core/config/conventions/agent-dir-resolution.md, the inlined-copies table).
# check-agents-parent-dir-sync.py reads these three lines.
_AGENTS_PARENT_DIR = "agents"
_SESSIONS_DIRNAME = "sessions"
_SESSION_DIRNAME = "session"

_SPACE = rb"[ \t\n\r\f\v]*"  # [[:space:]]* in the C locale the launchers match in
_UUID = rb"[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}"
_SID_AT_START = re.compile(rb"^" + _SPACE + rb"\{" + _SPACE + rb'"session_id"' + _SPACE + rb":" + _SPACE + rb'"(' + _UUID + rb')"')
_SID_ANYWHERE = re.compile(rb'"session_id"' + _SPACE + rb":" + _SPACE + rb'"([0-9A-Fa-f]{32}|' + _UUID + rb')"')
_DRIVE_PATH = re.compile(r"[A-Za-z]:[\\/]")
_WINDOWS_SYSTEM_DIRS = ("system32", "syswow64", "sysnative")
_TIMEOUT_SEEN = {}


def _agents_root(project_dir):
    return os.path.join(project_dir, _AGENTS_PARENT_DIR) if _AGENTS_PARENT_DIR else project_dir


def _entries(root, dotted):
    """The names a bash glob ``root/*`` expands to: every entry, and the dot-names only when the launcher sets dotglob."""
    with os.scandir(root) as it:
        return [entry.name for entry in it if dotted or not entry.name.startswith(".")]


def _read(path, limit):
    """A file's bytes, or None when it holds more than ``limit``: a file not read whole is a file not judged."""
    with open(path, "rb") as fh:
        data = fh.read(limit + 1)
    return None if len(data) > limit else data


def _plain_text(payload):
    """True for a payload a launcher's ``case`` reads the way ``in`` reads it here: valid UTF-8."""
    try:
        payload.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _same_path_for_bash(path):
    """True for a path the launcher's bash and this process resolve to one file: absolute, and on Windows in drive form."""
    return bool(_DRIVE_PATH.match(path)) if os.name == "nt" else path.startswith("/")


def _first_timeout_is_usable(path):
    names = ("timeout.exe", "timeout") if os.name == "nt" else ("timeout",)
    for folder in path.split(os.pathsep):
        if not folder:
            continue
        for name in names:
            candidate = os.path.join(folder, name)
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return os.path.basename(os.path.normpath(folder)).lower() not in _WINDOWS_SYSTEM_DIRS
    return False


def _bounded_read_available(env):
    """True when the child was told its stdin ends (the dispatcher's flag) and the first ``timeout`` on its PATH is one a
    launcher can bound ``cat`` with. A Windows system folder holds an unrelated program of that name; where that one
    comes first the launcher's cheap exit is not the path it takes, so the child runs."""
    path = env.get("PATH")
    if env.get("HOOK_DISPATCHER_STDIN_EOF") != "1" or not path:
        return False
    if path not in _TIMEOUT_SEEN:
        _TIMEOUT_SEEN[path] = _first_timeout_is_usable(path)
    return _TIMEOUT_SEEN[path]


def _session_not_parked(payload, project_dir, env):
    """parked-body-gate.sh, _pbg_unparked: the session has exactly one binding and either no Body manifest, or one
    manifest of at most 64 lines whose single body_state line says active."""
    found = _SID_AT_START.match(payload[:200])
    if found is None:
        return False
    sid = found.group(1).decode("ascii")
    root = _agents_root(project_dir)
    bindings, manifests = 0, []
    for name in _entries(root, dotted=False):
        base = os.path.join(root, name, _SESSIONS_DIRNAME, sid)
        if os.path.isfile(os.path.join(base, "binding.yaml")):
            bindings += 1
        manifest = os.path.join(base, "body-manifest.yaml")
        if os.path.isfile(manifest):
            manifests.append(manifest)
    if bindings != 1 or len(manifests) > 1:
        return False
    if not manifests:
        return True
    data = _read(manifests[0], 65536)
    if data is None or b"\x00" in data:
        return False
    lines = data.split(b"\n")
    if lines[-1] == b"":
        lines.pop()
    if len(lines) > 64:
        return False
    lines = [line[:-1] if line.endswith(b"\r") else line for line in lines]  # CRLF line ends read as LF, as the launcher reads them
    states = [line for line in lines if line.startswith(b"body_state:")]
    return len(states) == 1 and states[0] in (b"body_state: 'active'", b"body_state: active")


def _body_not_closing(payload, project_dir, env):
    """claimless-advisory-gate.sh, _cag_session_dir: no Body of this session has a manifest and a body-progress whose
    first line names close or release. Read wider than the launcher (dot-names too, the word anywhere in the line, any
    number of Bodies), so it can only keep in a child the launcher would have let go."""
    found = _SID_ANYWHERE.search(payload)
    if found is None:
        return False
    sid = found.group(1).decode("ascii")
    root = _agents_root(project_dir)
    for name in _entries(root, dotted=True):
        base = os.path.join(root, name, _SESSIONS_DIRNAME, sid)
        progress = os.path.join(base, "body-progress")
        if not os.path.isfile(progress) or not os.path.isfile(os.path.join(base, "body-manifest.yaml")):
            continue
        with open(progress, "rb") as fh:
            head = fh.read(4096)
        if b"\n" not in head and len(head) == 4096:
            return False
        first = head.split(b"\n", 1)[0]
        if b"close" in first or b"release" in first:
            return False
    return True


def _no_sealed_surface_named(payload, project_dir, env):
    """sealed-surface-gate.sh: the needle cache is current for the config it names, and the payload matches no needle."""
    cache = env.get("SEALED_SURFACES_CACHE") or os.path.join(project_dir, "core", "logs", "sealed-surface-needles")
    if not _same_path_for_bash(cache):
        return False
    data = _read(cache, 65536)
    if data is None or b"\x00" in data:
        return False
    lines = data.split(b"\n")
    needle = lines[0][:-1] if lines[0].endswith(b"\r") else lines[0]
    config = lines[1] if len(lines) > 1 else b""
    config = config[:-1] if config.endswith(b"\r") else config
    if not needle or not config:
        return False
    try:
        needle_text, config_path = needle.decode("ascii"), config.decode("utf-8")
    except UnicodeDecodeError:
        return False
    want = env.get("SEALED_SURFACES_CONFIG") or ""
    world = env.get("MIND_WORLD") or ""
    if not want and world:
        want = (world[:-1] if world.endswith("/") else world) + "/conventions/sealed-surfaces.md"
    if want and want != config_path:
        return False
    if not _same_path_for_bash(config_path):
        return False
    if os.path.exists(config_path) and os.stat(config_path).st_mtime_ns != os.stat(cache).st_mtime_ns:
        return False
    return not hook_registry.can_fire({"needles": [needle_text]}, payload)


def _no_stop_signal(payload, project_dir, env):
    """stop-signal-relay.sh: no agent holds a stop-requested or loop-stall-notice file, and the launcher can bound its
    read. The launcher globs with dotglob and tests with -e; a dangling link counts here as well."""
    if not _bounded_read_available(env):
        return False
    root = _agents_root(project_dir)
    for name in _entries(root, dotted=True):
        state = os.path.join(root, name, _SESSION_DIRNAME)
        if os.path.lexists(os.path.join(state, "stop-requested")) or os.path.lexists(os.path.join(state, "loop-stall-notice")):
            return False
    return True


def _no_close_script_named(payload, project_dir, env):
    """iteration-close-reminder.sh: a bounded read that names neither close script and carries no backslash-u escape."""
    if not _bounded_read_available(env) or not _plain_text(payload):
        return False
    return not any(word in payload for word in (b"iteration-close.sh", b"recurring-close.sh", b"\\u"))


def _no_push_or_merge(payload, project_dir, env):
    """deploy-detect-hook.sh: the payload holds neither word its first case looks for."""
    return _plain_text(payload) and b"push" not in payload and b"pr merge" not in payload


def _no_fetch_command(payload, project_dir, env):
    """context-reads-record-bash-fetch.sh: the payload matches none of the six patterns of its first case."""
    if not _plain_text(payload) or any(word in payload for word in (b"http", b"gh pr", b"gh issue", b"gh api")):
        return False
    git = payload.find(b"git ")
    return git < 0 or (payload.find(b"show", git + 4) < 0 and payload.find(b"cat-file", git + 4) < 0)


_SCRIPTS = "bash $CLAUDE_PROJECT_DIR/core/scripts/"

# check name -> (the one command it answers for, the check). A registry entry names the check; the command must match.
PREDICATES = {
    "session-not-parked": (_SCRIPTS + "parked-body-gate.sh", _session_not_parked),
    "body-not-closing": (_SCRIPTS + "claimless-advisory-gate.sh", _body_not_closing),
    "no-sealed-surface-named": (_SCRIPTS + "sealed-surface-gate.sh", _no_sealed_surface_named),
    "no-stop-signal": (_SCRIPTS + "stop-signal-relay.sh", _no_stop_signal),
    "no-close-script-named": (_SCRIPTS + "iteration-close-reminder.sh", _no_close_script_named),
    "no-push-or-merge": (_SCRIPTS + "deploy-detect-hook.sh", _no_push_or_merge),
    "no-fetch-command": (_SCRIPTS + "context-reads-record-bash-fetch.sh", _no_fetch_command),
}


def passes_in_silence(spec, payload, project_dir, env):
    """True when ``spec`` names a check, its command is the one that check answers for, and the check says the launcher
    would exit 0 in silence. ``env`` is the environment the child would be handed. False for everything else."""
    name = spec.get("silent_when") if isinstance(spec, dict) else None
    entry = PREDICATES.get(name) if isinstance(name, str) else None
    if entry is None or spec.get("command") != entry[0]:
        return False
    if not isinstance(payload, bytes) or not payload or b"\x00" in payload:
        return False
    if not isinstance(project_dir, str) or not project_dir or not isinstance(env, dict):
        return False
    try:
        return entry[1](payload, project_dir, env) is True
    except Exception:  # noqa: BLE001 -- a failure to decide runs the child
        return False
