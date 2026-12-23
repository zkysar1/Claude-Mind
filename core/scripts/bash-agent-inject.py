#!/usr/bin/env python3
"""PreToolUse[Bash] hook -- auto-stamp MIND_AGENT on every Bash command.

Resolves the agent binding for the current SID via the canonical resolver
(Phase 2.6: tries agents/<name>/sessions/<SID>/binding.yaml first, falls back
to the legacy .active-agent-<SID> file at PROJECT_ROOT). Prepends
`export MIND_AGENT=<name>; ` to tool_input.command, unless the LLM already
wrote MIND_AGENT= explicitly (override) or the resolved name is invalid.

SAFETY: fail open on ANY error. sys.exit(0) with no stdout on every reject
path. Claude Code treats "exit 0 with empty stdout" as "approve with no
mutation".

Invoked by bash-agent-inject.sh, which handles Python discovery on Windows.
"""

import sys
import os
import json
import re
import time
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
# Hooks run with cwd set by Claude Code, not this file's dir, so the resolver
# module is not importable by relative name without a sys.path hint.
sys.path.insert(0, str(SCRIPT_DIR))
# resolve_binding_with_diagnostics returns (binding, failure_reason) so the
# miss log can name the SPECIFIC failure mode instead of a single opaque
# "no_active_agent_binding" (). The legacy resolve() wrapper is no
# longer imported here — the diagnostics variant supersedes it for the hook.
from _session_binding import (
    resolve_binding_with_diagnostics,
    landed_mode_in,
    _agent_dir,
    _SESSIONS_DIRNAME,
)

# Shared helpers (): approve_no_mutation, stdin_json_or_approve.
# emit_deny added 2026-05-19 for the F4 cruft gate below — bash-agent-inject
# now has a deny path for agent-dir-shaped Bash cruft creation, in addition
# to its primary auto-injection role.
from hook_helpers import approve_no_mutation, stdin_json_or_approve, emit_deny  # noqa: E402

# Max age of an iteration-checkpoint that may still supply MIND_GOAL_ID
# (). Sized to outlive any real in-flight window -- the longest
# measured single work unit is 92 min -- while rejecting the days-stale
# agent-wide mirror described at the injection site below.
GOAL_ID_MAX_AGE_SEC = 6 * 3600

# Re-surface a pending stop at most this often (). Not a cadence the
# signal needs -- it is a NOISE bound on a hook that runs on every Bash call.
# 20s re-surfaces ~16x across the 324s detection window measured on the live
# vessel, which is many chances to be seen and few enough to stay readable.
STOP_SURFACE_INTERVAL_S = 20

# ---------------------------------------------------------------------------
# ARGV TRUNCATION GATE (, 2026-09-07)
#
# On Windows, a NATIVE parent process spawning MSYS2/Git-Bash with the command
# as one `-c` argument hits a fixed buffer in the MSYS2 runtime that SILENTLY
# TRUNCATES that argument. Measured: the cut lands at 8186 bytes; environment
# size does not move it (held identical across 5.6 KB / 13.6 KB / 69.6 KB
# environments), so it is a fixed buffer and not a shared budget. It is NOT
# imposed by the tool harness -- a plain Python subprocess spawn of the same
# bash truncates at the identical byte with no harness involved.
#
# Why this is worth a gate rather than a docs note: the failure MISATTRIBUTES.
# The harness wraps the command in `eval '<...>'`, so a cut landing inside the
# command leaves that quote unterminated and bash reports `unexpected EOF while
# looking for matching '` against a line number INSIDE the caller's own correct
# content. A cut landing past the closing quote instead truncates the harness's
# own trailing redirect, and the command runs to completion with no error at
# all. Both readings send the caller hunting a quoting bug that does not exist.
#
# POSIX is unaffected: there is no MSYS argv-reconstruction layer, and a single
# argv element is bounded far higher. The gate is platform-gated to Windows and
# is a no-op everywhere else -- a Linux agent must NOT inherit this budget.
#
# Cost: one encode + one compare on a string already built. No new process, no
# new file read. The tunables resolve once at import, not per call.
#
# Escape hatch: set MIND_ARGV_CAP in the environment Claude Code is launched
# from -- a byte count overrides the measured cap, and 0 disables the gate
# entirely (the truncation still happens; only the warning goes away).
# ---------------------------------------------------------------------------
ARGV_CAP_BYTES = 8186
# Composed length = len(new_command) + this. Derived by measurement rather than
# assumed: total composed minus the caller's own command = 743 wrapper bytes,
# of which this hook's injected exports are already counted inside
# new_command, leaving the harness preamble plus its trailing redirect.
ARGV_WRAPPER_BYTES = 424
# Absorbs per-session variation in the wrapper (temp-dir path length, shell
# snapshot filename) so the gate fires slightly early rather than slightly late.
ARGV_SAFETY_MARGIN = 128

try:
    _ARGV_CAP = int((os.environ.get("MIND_ARGV_CAP") or "").strip()
                    or ARGV_CAP_BYTES)
except (ValueError, TypeError):
    _ARGV_CAP = ARGV_CAP_BYTES
# sys.platform is 'win32' under Windows Python, 'msys'/'cygwin' under an MSYS
# interpreter. Any of the three means the native-parent boundary is in play.
_ARGV_GATE_ON = _ARGV_CAP > 0 and sys.platform.startswith(("win", "cygwin", "msys"))
_ARGV_MAX_COMMAND = _ARGV_CAP - ARGV_WRAPPER_BYTES - ARGV_SAFETY_MARGIN


def _argv_gate_reason(new_command: str, injected: int) -> str:
    """Return a deny reason if new_command would be truncated, else ''.

    Pure and side-effect free so it is unit-testable without a hook envelope.
    """
    if not _ARGV_GATE_ON:
        return ""
    size = len(new_command.encode("utf-8", "replace"))
    if size <= _ARGV_MAX_COMMAND:
        return ""
    budget = _ARGV_MAX_COMMAND - injected
    return (
        f"Bash argv gate: this command is {size} bytes, over the "
        f"{_ARGV_MAX_COMMAND} usable on this platform.\n\n"
        f"Windows/MSYS SILENTLY truncates a `-c` argument at {_ARGV_CAP} bytes "
        f"when a native parent spawns Git Bash. Environment size does not "
        f"change it. Truncation is silent and misattributing: your command is "
        f"wrapped in `eval '...'`, so a cut inside it reports `unexpected EOF "
        f"while looking for matching '` at a line number inside your own "
        f"CORRECT content, and a cut past the closing quote lets the command "
        f"run with no error at all.\n\n"
        f"Budget: cap {_ARGV_CAP} - wrapper {ARGV_WRAPPER_BYTES} - margin "
        f"{ARGV_SAFETY_MARGIN} = {_ARGV_MAX_COMMAND}, minus {injected} bytes "
        f"of injected exports, leaves ~{budget} bytes for your command.\n\n"
        f"Fix -- keep the payload out of the argv:\n"
        f"  1. Write each long body with the Write tool, then send a SHORT "
        f"Bash call that consumes those files.\n"
        f"  2. Pass it on stdin:      printf %s \"$P\" | bash -s\n"
        f"  3. Or via an env var:     BIGV=\"$(cat f)\" bash -c 'use $BIGV'\n"
        f"Routes 2 and 3 are measured intact at 20,037 bytes.\n\n"
        f"This gate is Windows-only and does not apply on POSIX. To disable, "
        f"set MIND_ARGV_CAP=0 in the environment the CLI is launched from."
    )


def _sanitize_reason(reason: str) -> str:
    """Reduce a reason string to a filesystem-safe sentinel-key fragment.

    Reasons are short kebab-case tokens from resolve_binding_with_diagnostics
    (e.g. "binding-yaml-missing", "session-id-mismatch"). Defensive scrub:
    keep [a-z0-9-], collapse anything else to '-', cap length. Guarantees the
    `<sid>__<reason>` sentinel path never escapes the sentinels dir even if a
    future reason carries unexpected characters.
    """
    safe = re.sub(r"[^a-z0-9-]", "-", (reason or "unknown").lower())
    return safe[:48] or "unknown"


def _binding_resolved_dir(project_root: Path) -> Path:
    return project_root / "core" / "logs" / "bash-inject-resolved"


def _mark_binding_resolved(sid: str, project_root: Path, agent: str = "") -> None:
    """Record that this SID resolved to an agent at least once this session.

    A memo at `core/logs/bash-inject-resolved/<sid>` that holds the agent's
    name (a zero-byte file before g-115-1146). Its presence
    lets a SUBSEQUENT miss distinguish "binding was never there"
    (first Bash before /start — expected, low-signal) from
    "binding-yaml-mid-session-disappeared" (the canonical g-115-1146 bug:
    injection worked, then silently stopped). Fail-open: any error swallowed.
    """
    try:
        if not sid or any(c in sid for c in ("/", "\\", "\n", "\r", " ")) or ".." in sid:
            return
        d = _binding_resolved_dir(project_root)
        d.mkdir(parents=True, exist_ok=True)
        # Store the resolved agent NAME (was a zero-byte touch) so a later
        # transient resolve failure can fail SAFE -- reuse this SID's bound agent
        # instead of fail-open to the first agent ( cross-agent hazard).
        # A memo that already holds this name is written over in place, never
        # emptied first: calls of one session run side by side, and a sibling
        # that reads the memo empty at that moment has no name for exactly
        # that fail-safe (). Only another name is emptied first.
        # Opened to read as well, and in binary: the read is what tells a memo
        # that needs no emptying, and what it compares is what is on disk. One
        # byte more than the name is read, so that a longer memo that starts
        # with the name is not taken for it.
        data = (agent or "").encode("utf-8")
        fd = os.open(str(d / sid), os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o666)
        try:
            if os.read(fd, len(data) + 1) not in (b"", data):
                os.ftruncate(fd, 0)
            os.lseek(fd, 0, 0)
            os.write(fd, data)
        finally:
            os.close(fd)
    except Exception:
        pass


def _binding_was_resolved(sid: str, project_root: Path) -> bool:
    """True if a resolution memo exists for this SID. Fail-open False."""
    try:
        if not sid or any(c in sid for c in ("/", "\\", "\n", "\r", " ")) or ".." in sid:
            return False
        return (_binding_resolved_dir(project_root) / sid).exists()
    except Exception:
        return False


def _last_resolved_agent(sid: str, project_root: Path) -> str:
    """The agent this SID last resolved to (from the memo), or '' if none.

    Lets a transient binding-resolve failure fail SAFE: a SID is bound to one
    agent for its session lifetime, so reusing the last-known name routes the
    call to the CORRECT agent rather than fail-open to the first agent. The
    name is strictly validated before any caller injects it into a shell
    export clause (defense vs a tampered memo), and must name an agent with a
    local-paths.conf: the resolver binds no other, so a name without one is a
    torn or stale memo (g-378-18880). Fail-open '' on any error.
    """
    try:
        if not sid or any(c in sid for c in ("/", "\\", "\n", "\r", " ")) or ".." in sid:
            return ""
        p = _binding_resolved_dir(project_root) / sid
        if not p.exists():
            return ""
        name = p.read_text(encoding="utf-8").strip()
        if not re.fullmatch(r"[A-Za-z0-9._-]+", name or ""):
            return ""
        return name if (_agent_dir(project_root, name) / "local-paths.conf").is_file() else ""
    except Exception:
        return ""


def _log_binding_miss_once(sid: str, project_root: Path, reason: str = "binding-yaml-missing") -> None:
    """Defense-in-depth diagnostic when binding resolution returns no agent.

    Fires only when bash-agent-inject attempted to resolve the SID binding
    AND the caller did NOT write an explicit `MIND_AGENT=` override. Per-(SID,
    reason) one-shot via a zero-byte sentinel — a NO_AGENT session logs each
    DISTINCT failure mode once, not once per Bash call, and not collapsed
    across modes.

    Per-(SID, reason) rather than per-SID (g-115-1187): the prior per-SID
    sentinel suppressed EVERY miss after the first for a SID. The canonical
    g-115-1146 incident — injection working then silently stopping mid-session
    — produced ZERO additional log lines because the session-start miss had
    already set the SID's only sentinel. Keying the sentinel on (sid, reason)
    means a "binding-yaml-mid-session-disappeared" miss logs even when an
    earlier "binding-yaml-missing" miss for the same SID already fired.

    Discoverability path (the whole reason this exists):
      1. User notices that MIND_AGENT injection isn't happening for some session.
      2. User greps `core/logs/bash-inject-misses.jsonl`.
      3. Each line names a SID + the SPECIFIC failure reason that hit this hook.
      4. The `hint` field tells them the two fixes: `/start <agent-name>` to
         create the binding, or prefix the Bash command with `MIND_AGENT=<name>`
         for one-off cross-agent probes.

    Sink location (2026-05-19 relocation, plan v1 step 0.13-0.14):
      Sentinels under `core/logs/bash-inject-sentinels/<sid>__<reason>`; log at
      `core/logs/bash-inject-misses.jsonl`. Both gitignored.

    Fail-open invariant (PreToolUse hook contract):
      ANY exception here is swallowed. The hook MUST never block the Bash call
      because of a diagnostic write. The whole function is wrapped in try/except.

    SID-shape protection: rejects path-traversal characters before constructing
    the sentinel path. `reason` is additionally scrubbed via _sanitize_reason,
    so neither component can escape the sentinels dir.
    """
    try:
        if not sid or any(c in sid for c in ("/", "\\", "\n", "\r", " ")) or ".." in sid:
            return
        safe_reason = _sanitize_reason(reason)
        logs_dir = project_root / "core" / "logs"
        sentinels_dir = logs_dir / "bash-inject-sentinels"
        sentinels_dir.mkdir(parents=True, exist_ok=True)
        sentinel = sentinels_dir / f"{sid}__{safe_reason}"
        if sentinel.exists():
            return
        # Touch first so a concurrent hook instance sees the sentinel and
        # short-circuits, even before our log-line append flushes. Race-tolerant
        # by design: if two hooks both write the same record, that's a single
        # extra line — not a correctness problem.
        sentinel.touch()
        log_path = logs_dir / "bash-inject-misses.jsonl"
        # Rotation (2026-05-19, plan v1 step 0.4): cap the log at ~100 KB by
        # truncating to the last 200 lines before append. Without this the
        # file grew forever (one record per unique NO_AGENT SID across the
        # repo's lifetime). 200 lines is plenty for diagnostic context — every
        # entry is a single SID + reason + hint. Rotation failure is swallowed
        # so it never blocks the log write (PreToolUse fail-open contract).
        try:
            if log_path.exists() and log_path.stat().st_size > 100_000:
                lines = log_path.read_text(encoding="utf-8").splitlines()
                if len(lines) > 200:
                    log_path.write_text(
                        "\n".join(lines[-200:]) + "\n", encoding="utf-8"
                    )
        except Exception:
            pass
        record = json.dumps({
            "ts": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
            "sid": sid,
            "reason": reason,
            "hint": "Run /start <agent-name>, or prefix the Bash command with MIND_AGENT=<name>.",
        })
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(record + "\n")
    except Exception:
        pass


_AGENT_DIR_CRUFT_PATTERNS_CACHE = {}

# A pasted copy of this hook's own prefix (). Worker Bodies paste the
# prefix main() injects (export PATH=...; ... export MIND_SID=<sid>;) at the head
# of their own commands. An exact copy is served unchanged by main()'s startswith
# check; a copy with a mistyped session id fails it, gets the right prefix
# prepended, and then re-exports the wrong id AFTER it, which wins. Measured
# 2026-11-18: 92 pasted prefixes in 24 h on 6 Bodies, 19 of them (one Body, 3 h)
# wrong in the last character of MIND_SID and of BODY_WM_PATH's session segment.
# A claim made under one landed on a session that does not exist: its resume
# missed the real manifest, and held_claims() of the real session could not see it.
# Only the LEADING run of export clauses is read (where every pasted prefix sat),
# and only a session-id-shaped literal counts, so a $VAR value, a quoted pattern
# or prose later in the command never matches.
_HEAD_EXPORT_RE = re.compile(
    r"""\s*export\s+([A-Za-z_][A-Za-z0-9_]*)=("[^"]*"|'[^']*'|[^\s;&|]*)\s*(?:;|&&)""")
_SID_SHAPE_RE = re.compile(r"[0-9A-Fa-f][0-9A-Fa-f-]{7,}")


def _pasted_sid_mismatch(command: str, sid: str) -> str:
    """A deny reason when the command's leading export clauses name a session
    other than `sid` (MIND_SID, or the sessions/<id>/ segment of BODY_WM_PATH);
    '' otherwise."""
    pos = 0
    while True:
        m = _HEAD_EXPORT_RE.match(command, pos)
        if not m:
            return ""
        name, value = m.group(1), m.group(2).strip("\"'")
        named = ""
        if name == "MIND_SID":
            named = value
        elif name == "BODY_WM_PATH":
            seg = re.search(r"/sessions/([^/]+)/", value)
            named = seg.group(1) if seg else ""
        if named and named != sid and _SID_SHAPE_RE.fullmatch(named):
            at = next((i for i, (a, b) in enumerate(zip(named, sid)) if a != b),
                      min(len(named), len(sid)))
            return (
                f"bash-agent-inject refused this call: its own `export {name}=...` "
                f"names a session that is not this one (the session id differs from "
                f"this session's at character {at + 1}). This hook already puts the "
                f"export clauses, with this session's id, at the head of every Bash "
                f"call, and an export in your command runs after them and wins, so "
                f"this call would act for a session that does not exist here: a "
                f"claim made under it is invisible to your own held-claim check and "
                f"does not resume your manifest (g-353-13570). Drop the export "
                f"clauses from the head of your command and run it again; the hook "
                f"adds them."
            )
        pos = m.end()


def _strip_bash_strings(command: str) -> str:
    """Approximate bash quote-stripping: replace contents of '...', "...", and
    `...` literals with empty markers so a regex scan doesn't false-positive
    on patterns that appear ONLY inside string arguments to other commands.

    Limitations: doesn't handle backslash-escaped quotes, $'...' ANSI-C
    quoting, or heredoc bodies. Good enough for the F4 gate's purpose —
    the common false positives (echo '... bravo/session ...', python -c
    "...bravo/session...", grep "bravo/session" file) all use straight
    quoting and get neutralized.

    Heredoc bodies (<<EOF ... EOF) are NOT stripped here — content piped
    into a tool via heredoc is exactly the case F4 wants to catch (e.g.,
    `cat <<EOF > bravo/session/X`), so leaving heredoc content visible to
    the regex is correct. The redirect target `> bravo/session/X` lives
    on the heredoc opener line, NOT inside the heredoc body.
    """
    out = []
    i = 0
    n = len(command)
    while i < n:
        c = command[i]
        if c == "'":
            j = command.find("'", i + 1)
            if j == -1:
                break  # unterminated string — stop, don't mangle the rest
            out.append("''")
            i = j + 1
        elif c == '"':
            j = command.find('"', i + 1)
            if j == -1:
                break
            out.append('""')
            i = j + 1
        elif c == '`':
            j = command.find('`', i + 1)
            if j == -1:
                break
            out.append('``')
            i = j + 1
        else:
            out.append(c)
            i += 1
    return ''.join(out)


def _detect_agent_dir_cruft(command: str, project_root: Path):
    """F4 cruft gate (2026-05-19): detect Bash commands that would create
    `<agentname>/session/...` at PROJECT_ROOT instead of the canonical
    `agents/<agentname>/session/...`. The L1 path-resolution hook gates
    Write/Edit/MultiEdit; Bash redirects + mkdir bypass it. This Bash-level
    gate closes that hole.

    Two write-context patterns are detected:
      A. `mkdir [-flags] <agent>/session[/...]`
      B. `>` or `>>` redirect target `<agent>/session/...`

    String literals are stripped first via _strip_bash_strings so patterns
    that appear ONLY inside quoted arguments to other commands (test data
    in echo, search patterns in grep, JSON content in python -c) don't
    fire the gate. The L1 path-resolution hook applies the same regex
    strategy implicitly by only inspecting tool_input.file_path — the
    F4 gate has to do quote-stripping explicitly because Bash command
    text is a string blob.

    Negative lookbehind on the agent name excludes path-component characters
    (alphanumeric, /, ., -, _, \\) so `agents/bravo/session/...` and
    `./bravo/session/...` and `lib/bravo/session/...` are NOT matched —
    only the bare `bravo/session/...` cruft form.

    Returns the matched agent name on hit, None otherwise. Fail-open on
    any exception — F4 is preventive, not a safety gate.
    """
    try:
        if not command or "/session" not in command:
            return None
        agents_dir = project_root / "agents"
        if not agents_dir.is_dir():
            return None
        # Cache per project_root; agents/ dirlist is stable across a single
        # session and re-reading on every Bash call is wasted I/O.
        cache_key = str(agents_dir)
        names = _AGENT_DIR_CRUFT_PATTERNS_CACHE.get(cache_key)
        if names is None:
            names = sorted(
                d.name for d in agents_dir.iterdir()
                if d.is_dir() and not d.name.startswith('.')
            )
            _AGENT_DIR_CRUFT_PATTERNS_CACHE[cache_key] = names
        if not names:
            return None
        # Strip quoted strings before scanning. See _strip_bash_strings.
        scan_text = _strip_bash_strings(command)
        if "/session" not in scan_text:
            return None
        name_alt = '|'.join(re.escape(n) for n in names)
        # Pattern A: mkdir with -flags then bare <agent>/session
        pat_mkdir = re.compile(
            r'\bmkdir\b\s+(?:-[a-zA-Z]+\s+)*'
            r'(?<![A-Za-z0-9_/.\\-])(' + name_alt + r')/session\b'
        )
        # Pattern B: redirect target — > or >> followed by bare <agent>/session
        pat_redirect = re.compile(
            r'>>?\s*(?<![A-Za-z0-9_/.\\-])(' + name_alt + r')/session(?:/|\b)'
        )
        m = pat_mkdir.search(scan_text) or pat_redirect.search(scan_text)
        if m:
            return m.group(1)
    except Exception:
        return None
    return None


def _maybe_tick_heartbeat(agent: str, sid: str, project_root: Path) -> None:
    """Keep THIS Body's liveness fresh at TOOL-CALL cadence ().

    Every other heartbeat-tick.sh caller is keyed to loop structure — one tick
    per iteration, one per diary write, one per 60s of a sanctioned sleep. A
    runner that issues tool calls for hours without completing an iteration or
    writing a breadcrumb therefore reads as DEAD to every consumer of the
    signal: the worker's reducer-liveness poll parks the Body, an observer
    /stop or /start --recover treats the runner as crashed, and a peer box may
    stale-break its lease. Measured 2026-08-28 (coach on a fleet box, a served 27B):
    precheck alone ran 1h53m, the claim heartbeat aged to 6544s, the worker
    parked on "Reducer STALE". This hook fires before EVERY Bash call, so a
    tick from here tracks the model's pace. It does not cover a stretch with
    no Bash call, which is why presence-tick.py ticks worker Bodies after
    every tool call too (g-375-80).

    The decision (carrier check, role split, stamps, rate limit) lives in
    _shared_tick.maybe_tick, shared with presence-tick.py so the two hooks
    tick a Body at most once per interval between them.

    DETACHED (see _shared_tick.spawn_detached): this hook is on the critical
    path of every tool call, and a tick blocked on a slow daemon would time the
    hook out and drop the MIND_AGENT injection for that call. Fail-open on
    every path, like every other clause in this hook.
    """
    try:
        import _shared_tick
        _shared_tick.maybe_tick(agent, sid, _agent_dir(project_root, agent) / "session",
                                project_root, SCRIPT_DIR)
    except Exception:
        pass


def _open_bash_window(agent: str, sid: str, project_root: Path, command: str,
                      tool_input: dict) -> None:
    """Open this command's in-flight window ().

    bash-edit-record.sh credits a file change to the one session whose Bash
    command was running when the file changed, so it needs each command's start.
    `command` must be the text that will RUN (the rewritten one when this hook
    rewrites it): PostToolUse receives that text and closes the window by its
    hash. Fail-open, like every other clause in this hook.
    """
    try:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", sid):
            return
        import _bash_inflight
        _bash_inflight.open_window(
            _agent_dir(project_root, agent) / _SESSIONS_DIRNAME / sid,
            _bash_inflight.command_key(command), tool_input.get("timeout"))
    except Exception:
        pass


def _maybe_surface_stop(agent: str, sid: str, project_root: Path, *,
                        worker_body: bool = False,
                        binding_mode: "str | None" = None) -> str:
    """Surface a PENDING STOP at TOOL-CALL cadence (). Returns the
    advisory text, or "" when there is nothing to say.

    `stop-requested` is read at exactly ONE place in the loop --
    aspirations/SKILL.md Phase -1.4's `session-signal-exists.sh stop-requested`
    -- so detection is keyed to loop STRUCTURE, and a mind that is not yet at
    that gate cannot see the signal however long it has been set. Measured on a
    live vessel 2026-09-13 (reserve 350s): the
    sidecar raised the signal at 16:49:25 and the mind first probed it at
    16:54:49 -- 324s later, with 26s of grace left. The split is the argument
    for putting the check HERE rather than earlier in the loop: 213s of that was
    /start still finishing, and only 111s was the loop's own preamble, so
    reordering /aspirations recovers at most a third and still misses. Raising
    the reserve does not help either -- turn_deadline = T0 + SOFT_S - RESERVE,
    so a larger reserve moves the raise EARLIER, into /start's own clear.

    THE PRECEDENT IS `_maybe_tick_heartbeat` ABOVE, same file, same reasoning
    one surface over: every other caller of that signal was keyed to loop
    structure too, and this hook is the only chokepoint that is both
    script-executed (guard-399: not a model electing to run a line) and
    independent of which skill is running. Detection here is ONE Bash call.

    ADVISORY, NEVER A DENY. A hook that blocked Bash on a pending stop would
    wedge the very consolidation the stop is asking for -- the mind needs tool
    calls to consolidate and hand off. The message rides the structured allow
    payload, which is the only channel that reaches the model.

    NOT COVERED, deliberately: a WORKER Body's per-session
    `sessions/<sid>/stop-requested`. worker-loop reads that at Phase -0-stop,
    FIRST on every re-entry, so its detection latency is one turn rather than
    324s and there is no gap here to close.

    IT NAMES THE HANDLER, NOT THE PHASE (g-373-16 R3). The text used to say "go
    to Phase -1.4". Measured 2026-09-14 on a dev vessel: the
    stop was raised while the mind was still on /start's last page. It read that
    sentence, declined to boot, and ended the turn with neither consolidation
    nor handoff -- and Phase -1.4 is not reachable from inside /start.
    Phase -1.4 does exactly one thing with the signal: it invokes
    Skill(aspirations-graceful-stop). That skill needs no loop context, so
    naming it gives /start, /boot and mid-iteration the same executable route.

    SILENT FOR A SESSION THAT DOES NOT OWN THE AGENT-LEVEL STOP, because the
    handler must never run there: a worker Body (`worker_body`, the forked-WM
    predicate main() already computes; its own stop is the per-session file
    above), and a reader/assistant session (`binding_mode`, which includes a
    RUNNING-branch observer). An UNBOUND session (`binding_mode` None) still
    hears it. On that same vessel the drive session's SID had NO binding at all,
    so unbound is the population this route exists for (rb-9476). The residual,
    stated: an unbound fleet terminal that names an agent in its command line
    hears it too.

    Fail-open on every path, like every other clause in this hook.
    """
    try:
        if not agent:
            return ""
        if worker_body or (binding_mode or "").strip() in ("reader", "assistant"):
            return ""
        state_dir = _agent_dir(project_root, agent) / "session"
        if not (state_dir / "stop-requested").is_file():
            return ""
        # stop-loop means the stop has already been sanctioned to exit; the
        # obligation is discharged and re-announcing it would be noise.
        if (state_dir / "stop-loop").exists():
            return ""
        safe_sid = sid if sid and not any(
            c in sid for c in ("/", "\\", "\n", "\r", " ")) and ".." not in sid else "nosid"
        stamp = project_root / "core" / "logs" / "stop-surface-hook" / safe_sid
        now = time.time()
        try:
            if now - stamp.stat().st_mtime < STOP_SURFACE_INTERVAL_S:
                return ""
        except OSError:
            pass
        # Stamp BEFORE building the message, the same order _maybe_tick_heartbeat
        # uses, so a failure below cannot re-fire on every subsequent call.
        try:
            stamp.parent.mkdir(parents=True, exist_ok=True)
            stamp.touch()
        except OSError:
            return ""
        try:
            age = int(now - (state_dir / "stop-requested").stat().st_mtime)
            age_txt = f"{age}s ago"
        except OSError:
            age_txt = "at an unreadable time"
        return (
            f"[stop-pending] `agents/{agent}/session/stop-requested` was set {age_txt} "
            "and `stop-loop` is not set, so the stop has NOT yet been honored. Finish the "
            "tool call in flight, then invoke Skill(aspirations-graceful-stop) -- the "
            "handler aspirations Phase -1.4 calls. It works from anywhere, including "
            "inside /start or /boot, so do not wait to reach the loop and do not start "
            "/boot or new work first: it consolidates, writes the handoff and sets the "
            "target mode. Do NOT clear the signal yourself -- only /stop and that handler "
            "may write stop-loop (stop-hook-compliance.md rule 2). (PreToolUse[Bash] "
            "hook, g-373-16.)"
        )
    except Exception:
        return ""


def main():
    data = stdin_json_or_approve()

    tool_input = data.get("tool_input") or {}
    command = tool_input.get("command", "") or ""
    sid = data.get("session_id", "") or ""

    # F4 cruft gate (2026-05-19) — fires regardless of SID. A Bash command
    # without a SID context is still capable of creating PROJECT_ROOT
    # cruft via the agent-dir-shaped pattern, and the educational message
    # below tells the caller exactly how to fix it. Runs BEFORE the SID
    # short-circuit so the gate covers all Bash invocations.
    cruft_agent = _detect_agent_dir_cruft(command, SCRIPT_DIR.parent.parent)
    if cruft_agent:
        emit_deny(
            f"Bash cruft gate (F4) refused command: detected "
            f"`{cruft_agent}/session/` pattern without the required "
            f"`agents/` parent prefix.\n\n"
            f"Canonical path: agents/{cruft_agent}/session/...\n"
            f"Or via helper:  $(bash -c 'source core/scripts/_paths.sh && "
            f"agent_dir {cruft_agent}')/session/...\n\n"
            f"Background: the L1 path-resolution hook gates Write/Edit/"
            f"MultiEdit tools but NOT Bash, so a `mkdir -p {cruft_agent}/"
            f"session && echo X > {cruft_agent}/session/Y` would silently "
            f"create PROJECT_ROOT/{cruft_agent}/ cruft. This Bash-level "
            f"gate was added 2026-05-19 (fresh-eyes-code F4) to catch the "
            f"missing-prefix case. If your intent is to write under the "
            f"canonical location, add `agents/` before `{cruft_agent}`; "
            f"if you have a legitimate non-cruft use, restructure to avoid "
            f"the bare-name shape (e.g., use the canonical `agents/...` "
            f"path or invoke a helper that resolves it)."
        )

    # Without a session_id we have nothing useful to inject. Approve as-is --
    # but measure FIRST: truncation does not care whether a binding resolved,
    # and an unbound call carries no injected prefix, so it is measured raw.
    # Same reasoning as the F4 gate above: cover all Bash invocations.
    if not sid:
        _argv_reason = _argv_gate_reason(command, 0)
        if _argv_reason:
            emit_deny(_argv_reason)
        approve_no_mutation()

    # A pasted prefix naming another session (). Refused before
    # anything below runs, so a refused call ticks no heartbeat and opens no
    # Bash window.
    _pasted_reason = _pasted_sid_mismatch(command, sid)
    if _pasted_reason:
        emit_deny(_pasted_reason)

    # CRITICAL (do not "simplify" back to bare .as_posix()): MSYS bash's
    # directory lookup resolves only POSIX drive form (/c/...) — a PATH
    # entry in Windows form (C:/...) survives the export string intact
    # but executables inside it are unreachable (stat fails). Empirically
    # verified 2026-04-19 on this machine: `PATH="C:/tmp/x:$P" which ...`
    # reports "not found" while `PATH="/c/tmp/x:$P" which ...` succeeds.
    # On POSIX systems the regex doesn't match → identity → no-op.
    _posix = (SCRIPT_DIR / ".python-shim").as_posix()
    _m = re.match(r"^([A-Za-z]):(.*)", _posix)
    shim_path = f"/{_m.group(1).lower()}{_m.group(2)}" if _m else _posix

    # INJECTION POLICY — session-scoped vs agent-scoped:
    #   PATH (shim)    → ALWAYS injected when SID is set. Makes bare `python`
    #                    work without sourcing _paths.sh (Windows Store stub
    #                    eats system `python` otherwise).
    #   MIND_SID      → ALWAYS injected when SID is set. It is the authoritative
    #                    this-session SID for skill pseudocode (/stop runner vs
    #                    observer detection, /start Step 0 binding). See
    #                    guard-341 / rb-386. DO NOT make MIND_SID conditional —
    #                    it is the single source of truth for the current SID.
    #   MIND_AGENT    → injected whenever the SID binding resolves; absent only
    #                    when no binding exists yet (first Bash call of /start
    #                    Step 0). Caller overrides compose through SHELL SCOPING,
    #                    not through an injection skip (): a head
    #                    `export MIND_AGENT=other; ...` re-exports AFTER the
    #                    hook's clause and wins for the whole compound; a
    #                    per-statement `MIND_AGENT=other cmd` shadows the export
    #                    for that ONE statement only — exactly the documented
    #                    one-off cross-agent probe semantics. The pre-fix logic
    #                    skipped injection entirely when `MIND_AGENT=` appeared
    #                    ANYWHERE in the command, so a single per-statement
    #                    override left every OTHER statement of a compound
    #                    unbound — 28/28 real injection failures in the
    #                    2026-07-18 census were this shape, several planted by
    #                    skill pseudocode that prescribes the per-statement form
    #                    (e.g. `MIND_AGENT=<agent> py -3 ... verify-wake`).
    agent_clause = ""
    project_root = SCRIPT_DIR.parent.parent
    binding, fail_reason = resolve_binding_with_diagnostics(sid, project_root)
    # Transient I/O (OneDrive latency / AV scan / handle contention) can make
    # resolve spuriously return None for a SID whose binding is fine. Retry --
    # re-reading the actual binding yields the CORRECT current agent (no
    # staleness), unlike the memo fallback below.  hazard.
    if binding is None or not getattr(binding, "agent", ""):
        for _retry in range(2):
            binding, fail_reason = resolve_binding_with_diagnostics(sid, project_root)
            if binding is not None and binding.agent:
                break
    if binding is not None and binding.agent:
        agent_clause = f"export MIND_AGENT={binding.agent}; "
        # Record that this SID resolved at least once. A later miss can then
        # be classified as mid-session-disappeared rather than expected
        # first-call-before-/start. See _mark_binding_resolved ().
        _mark_binding_resolved(sid, project_root, binding.agent)
    elif not re.search(r"(^|[\s;&|(])MIND_AGENT=", command):
        # Defense-in-depth: surface SIDs that ran without a binding so the
        # silent-no-injection failure class becomes greppable instead of
        # invisible. The hook still fails open — no exception path here can
        # block the Bash call. See _log_binding_miss_once for the rationale.
        # The override-presence guard is kept HERE (miss-log suppression
        # only, per _log_binding_miss_once's contract): an unbound session
        # whose caller supplied an explicit MIND_AGENT= is handled, not a
        # miss worth logging. It no longer gates injection itself.
        #
        # Mid-session-disappeared upgrade (): a "binding-yaml-missing"
        # miss AFTER a prior successful resolve for this SID is the canonical
        #  bug (injection worked, then stopped) — promote the reason
        # so it greps distinctly from the expected first-Bash-before-/start miss.
        last = _last_resolved_agent(sid, project_root)
        if last:
            # Fail SAFE: transient resolve failure for a SID that resolved
            # earlier this session -- reuse its (immutable) bound agent rather
            # than fall through to the first agent.  hazard.
            agent_clause = f"export MIND_AGENT={last}; "
            _log_binding_miss_once(sid, project_root, "binding-resolve-transient-failsafe")
        else:
            if fail_reason == "binding-yaml-missing" and _binding_was_resolved(sid, project_root):
                fail_reason = "binding-yaml-mid-session-disappeared"
            _log_binding_miss_once(sid, project_root, fail_reason)
    else:
        # No binding resolvable but the caller wrote an explicit
        # MIND_AGENT= — treat as a handled cross-agent/one-off probe.
        # Failsafe memo reuse still applies so sibling statements without
        # the caller's per-statement prefix stay bound when possible.
        last = _last_resolved_agent(sid, project_root)
        if last:
            agent_clause = f"export MIND_AGENT={last}; "

    # Phase 1A () + reducer-aware routing (): per-Body WM routing
    # env. Inject BODY_WM_PATH when the bound session has a forked body-WM-FILE
    # (`sessions/<sid>/working-memory.yaml`), so CLI WM consumers (wm.py + the
    # gate scripts) route to the Body's forked WM instead of the agent-wide one.
    # The body-WM-file is created by /start FORK-BODY ONLY for a NON-reducer Body
    # (a 2nd+ worker); the REDUCER (the Body holding running-session-id) gets a
    # manifest but NO body-WM-file, so it stays on the agent-wide WM. Routing on
    # the FILE's existence (not the manifest's) is the backward-compat keystone:
    # one Body == the reducer == today's behavior. Fail-open: any stat error ->
    # no env -> agent-wide WM. See conventions/session-state.md "Phase 1B".
    body_clause = ""
    # Set to the per-session dir when this Body has a forked WM, so the
    # MIND_GOAL_ID block below reuses the stat this branch already paid for
    # instead of re-deriving (and re-stat'ing) the same predicate.
    _body_state_dir = None
    _landed = False
    _agent_m = (re.search(r"export MIND_AGENT=(\S+);", agent_clause)
                or re.search(r"(?:^|[\s;&|(])MIND_AGENT=([^\s;&|)]+)", command))
    if _agent_m:
        try:
            # F7 (): route the body-WM path through the rename-tracking
            # helpers instead of literal "agents"/"sessions" segments so an
            # AGENTS_PARENT_DIR / SESSIONS_DIRNAME rename stays single-sourced
            # in _session_binding (CLAUDE.md Agent-dir Resolution). Behavior-
            # identical today: _agent_dir(root, name) == root/"agents"/name and
            # _SESSIONS_DIRNAME == "sessions". No new module import (hot-path safe).
            _body_wm = (_agent_dir(SCRIPT_DIR.parent.parent, _agent_m.group(1))
                        / _SESSIONS_DIRNAME / sid / "working-memory.yaml")
            _forked = _body_wm.exists()
            # LANDED: the last call of a worker /stop (stop/SKILL.md Step 0.6)
            # rebinds its own session to reader or assistant and closes the Body.
            # From then on the session is not a worker and routes like any assistant
            # session: no BODY_WM_PATH, no BODY_ROLE, and no MIND_GOAL_ID read from
            # the iteration checkpoint the stop leaves behind. The 
            # objection below to routing on state does not apply: this binding
            # changes only at the session's own command boundary, written by its own
            # /stop, never under it by another process, and /start refuses a
            # reader or assistant bind on an ex-worker SID. One predicate, shared
            # with the heartbeat tick, both mode readers and the restore banner.
            _landed = _forked and landed_mode_in(_body_wm.parent) is not None
            if _forked and not _landed:
                # G3 (): BODY_ROLE=worker rides the SAME predicate, on
                # purpose. The design brief says to read the body MANIFEST for the
                # role; measured here, this function never reads the manifest — it
                # routes on the body-WM-FILE's existence, and per the invariant
                # documented above that file is created ONLY for a non-reducer Body.
                # So `_body_wm.exists()` already IS the worker predicate, and
                # deriving BODY_ROLE from it costs zero extra I/O on a hook that
                # runs before EVERY Bash call. Reading the manifest instead would
                # add a stat+parse per call to re-derive a fact this branch has.
                #
                # DECISION RE-DERIVED AND UPHELD (, 2026-08-05, zeta on
                # a fleet box / Linux 6.8.0-136-generic), with the reason CHANGED. The
                # latency claim above is true and NOT decisive; measured, N=20000,
                # against a 196-byte manifest:
                #     Path.exists()            1.49 us/call   (this branch, today)
                #     open+read+line-scan      8.24 us/call   =   5.5x
                #     open+read+yaml.safe_load 210.69 us/call = 141.6x
                # Against this hook's own interpreter spawn (13.84 ms, measured the
                # same turn) even the worst form adds ~1.5%. So do NOT defend
                # existence-routing on cost — the honest denominator makes that
                # argument too small to decide anything.
                #
                # What DOES decide it is that the two predicates differ in WHEN they
                # change. The file's existence is fixed for the session's lifetime;
                # `body_state` is written by another process. Routing on state means
                # that the moment the reducer merges a LIVE worker's fork
                # (body_state -> merged), BODY_WM_PATH vanishes mid-session and this
                # worker's subsequent wm-*.sh writes silently redirect to the
                # agent-wide WM — precisely the contamination the fork exists to
                # prevent, arriving without an error at the least predictable moment.
                # The failure mode that motivates the question (an EX-worker SID
                # mislabeled on re-bind) is handled where it belongs, at bind time:
                # /start refuses such a bind in all three branches (IDLE 0-pre2,
                # RUNNING-worker W-pre, RUNNING-observer 0-pre). A refusal at the
                # boundary beats a predicate that mutates under a running session.
                # COUPLING, stated so it fails loudly rather than silently: if a
                # REDUCER ever gains a `sessions/<sid>/working-memory.yaml`, this
                # export mislabels the reducer as a worker and the store rails
                # would suppress reducer-only writes. Any change to who gets a
                # body-WM-file MUST revisit this line and the rails keyed on it.
                # THE RAILS, ENUMERATED — an unnamed rail does not get revisited,
                # which is the whole point of writing them down (, from
                # fresh-eyes-code F-1 on the  diff):
                #   (a) this export (BODY_ROLE=worker) and the store rails it feeds;
                #   (b) core/scripts/stop-hook.sh `_BODY_WM` (~L292) — the worker-net
                #       that queues a Body for merge at turn-end. Added by 29af94108
                #       and keyed on the SAME predicate in a different file.
                # (b)'s blast radius is NARROWER than (a)'s and the difference is
                # structural, not incidental: it sits INSIDE the sid-mismatch guard,
                # so a REDUCER can never reach it whatever its WM state — the
                # mislabel-the-reducer failure this comment fears for (a) is
                # impossible for (b). The residual is OBSERVER sessions, which ARE
                # sid-mismatched: were an observer ever to gain a body-WM-file, the
                # net would BLOCK its turn-end in a loop. That cannot happen today
                # because the file is created by /start FORK-BODY only, for a
                # non-reducer Body, and an observer session forks no Body — so if
                # you change EITHER of those two facts, (b) is what breaks.
                #   (c) core/scripts/subagent-loop-skill-gate.py `reducer_loop_skill_in_worker`
                #       refuses /aspirations and /boot to a worker (2026-12-01), on this SAME
                #       predicate. It exempts the session running-session-id names, so a reducer
                #       mislabeled as in (a) still keeps its loop.
                _body_state_dir = _body_wm.parent
                body_clause = (f'export BODY_WM_PATH="{_body_wm.as_posix()}"; '
                               'export BODY_ROLE=worker; ')
        except OSError:
            body_clause = ""

    # MIND_GOAL_ID () — the in-flight goal id, for consumers that must
    # attribute work PER GOAL rather than per agent.
    #
    # WHY HERE. world/scripts/product-pr-flow.sh has read this var
    # forward-compatibly since 2026-08-01 and NOTHING set it, so its durable diary
    # row landed goal_id="" on every entry. That is not cosmetic: the diary is what
    # stranded-claim-sweep.py --apply reads, and that sweep decides PER GOAL — so a
    # merged PR, the strongest signal a product goal emits, was the one signal it
    # could not attribute. On 2026-08-12 it released a LIVE claim on 
    # mid-execution (bravo). The filing goal asked for "the widest chokepoint
    # that knows the id ... which already exports MIND_AGENT/MIND_SID" and named
    # aspirations-execute Phase 4 setup; those two are exported HERE, before EVERY
    # Bash call, so this function is the chokepoint it was pointing at.
    #
    # SOURCE + WHY NO NEW I/O. iteration-checkpoint.json, resolved exactly as
    # _paths.body_state_path resolves it (per-session file when this Body forked a
    # WM, agent-wide otherwise) — the SAME predicate, taken from the stat the body
    # branch above already performed, so the worker case adds zero stat calls. It is
    # written by aspirations-claim.sh via loop-state-save.sh at claim time and
    # removed by iteration-close.sh, so its lifetime IS the in-flight window.
    #
    # THE FRESHNESS GATE IS LOAD-BEARING, not defensive padding. Under own-cloud the
    # AGENT-WIDE checkpoint is a synced mirror of whichever box runs the reducer, so
    # a session with no fork (an observer, or a worker box reading the mirror) can
    # read one that is days old. Measured 2026-08-12: the agent-wide file named
    #  selected 2026-08-07 — five days stale — while the live per-session
    # file named . Exporting a WRONG goal id is strictly worse than
    # exporting none: it misattributes where "" merely abstains, which is the exact
    # failure this variable exists to fix. So a stale checkpoint is treated as absent.
    # The gate is deliberately ONE-SIDED (age only, no future bound): the mirror
    # hazard lies entirely in the past direction, and rejecting a slightly
    # future-dated stamp would suppress a genuinely fresh id under normal clock skew.
    #
    # The charset check is shell safety — the value is interpolated unquoted into the
    # export clause, and every real goal id is [a-z0-9-] (g-NNN-NN / pt-NNN).
    # Fail-open on every error path, like every other clause in this hook.
    goal_clause = ""
    if _agent_m and not _landed:
        try:
            _ck_dir = _body_state_dir or (
                _agent_dir(SCRIPT_DIR.parent.parent, _agent_m.group(1)) / "session")
            _ck = json.loads(
                (_ck_dir / "iteration-checkpoint.json").read_text(encoding="utf-8"))
            _gid = str(_ck.get("goal_id") or "").strip()
            _sel = str(_ck.get("selected_at") or "").strip()
            # WHOSE ANCHOR (). The per-session file is this Body's by its path.
            # The AGENT-WIDE file is shared by every session of this agent that forked no
            # working memory, so it names the goal of whichever sibling claimed last, and
            # exporting that into this session's Bash calls misattributes exactly as a
            # stale file does (a product-pr-flow diary row tagged with a sibling's goal).
            # It is this session's anchor only when loop-state-save stamped THIS session's
            # id into it: an older unstamped file, or one stamped by a sibling or by
            # another box's reducer, supplies nothing. _bash_inject_fast._goal_clause
            # mirrors this predicate.
            _own = _body_state_dir is not None or str(_ck.get("session_id") or "").strip() == sid
            if _own and _gid and _sel and re.fullmatch(r"[A-Za-z0-9._-]{1,64}", _gid):
                _age = (datetime.now()
                        - datetime.strptime(_sel, "%Y-%m-%dT%H:%M:%S")).total_seconds()
                if _age <= GOAL_ID_MAX_AGE_SEC:
                    goal_clause = f"export MIND_GOAL_ID={_gid}; "
        except (OSError, ValueError, TypeError, AttributeError):
            goal_clause = ""

    # A subagent's call: the payload names the subagent with agent_id (Claude Code's field,
    # and zakcode's since its ADR-0367) while session_id stays the parent's, so the call gets
    # the parent's MIND_SID below. MIND_SUBAGENT_ID is what lets subagent-write-guard tell
    # it from the parent's own call (). Same charset check as the goal clause.
    _sub_id = data.get("agent_id")
    subagent_clause = (f"export MIND_SUBAGENT_ID={_sub_id}; "
                       if isinstance(_sub_id, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,64}", _sub_id)
                       else "")

    # Liveness at tool-call cadence (). After the role/goal clauses so
    # it reuses the same resolved agent name; before the emit so it costs the
    # hook one stat per call and a detached spawn once per interval.
    _stop_advisory = ""
    if _agent_m:
        _maybe_tick_heartbeat(_agent_m.group(1), sid, project_root)
        # Pending-stop detection at the same cadence and for the same reason
        # (). Computed here, emitted with the payload below. Both role
        # facts are ones this function already holds: no extra I/O ( R3).
        _stop_advisory = _maybe_surface_stop(
            _agent_m.group(1), sid, project_root,
            worker_body=_body_state_dir is not None,
            binding_mode=getattr(binding, "mode", None) if binding is not None else None)

    expected_prefix = (f'export PATH="{shim_path}:$PATH"; '
                       f'{agent_clause}{body_clause}{goal_clause}{subagent_clause}'
                       f'export MIND_SID={sid};')
    if command.startswith(expected_prefix):
        if _agent_m:
            _open_bash_window(_agent_m.group(1), sid, project_root, command, tool_input)
        approve_no_mutation()

    new_command = f"{expected_prefix} {command}"

    # ARGV truncation gate (). Placed HERE, after new_command is
    # assembled, because the injected exports are part of what gets truncated
    # -- measuring the caller's raw command would under-count by the prefix
    # length and let a command through that still gets cut. No-op off Windows.
    _argv_reason = _argv_gate_reason(new_command, len(expected_prefix) + 1)
    if _argv_reason:
        emit_deny(_argv_reason)

    # After the last deny in this hook, so a command refused HERE opens no window.
    if _agent_m:
        _open_bash_window(_agent_m.group(1), sid, project_root, new_command, tool_input)

    # updatedInput replaces the whole tool_input per Claude Code's hook
    # contract, so preserve any other fields the LLM set.
    updated = {"command": new_command}
    for key in ("description", "timeout", "run_in_background"):
        if key in tool_input:
            updated[key] = tool_input[key]

    payload = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow",
            "updatedInput": updated,
        }
    }
    if _stop_advisory:
        # The DELIVERED advisory shape, not a guess: `allow` +
        # permissionDecisionReason ALONE was probed and did not reach the model
        # (; the five-probe table lives in trailing-echo-exit-gate.py).
        # The decision stays `allow` -- nothing is blocked, updatedInput is
        # preserved, and the injection this hook exists for is untouched.
        payload["hookSpecificOutput"]["permissionDecisionReason"] = _stop_advisory
        payload["hookSpecificOutput"]["additionalContext"] = _stop_advisory
        payload["systemMessage"] = _stop_advisory
    print(json.dumps(payload))


# Guard module-level execution so the helpers above are importable for tests
# (). The hook is invoked as `python3 bash-agent-inject.py` by
# bash-agent-inject.sh, so __name__ == "__main__" and behavior is unchanged;
# importing the module (test harness) no longer runs main() + sys.exit(0).
if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
    sys.exit(0)
