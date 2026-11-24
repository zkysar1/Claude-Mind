"""Shared predicate for the tail-devnull wait gate (owner go-ahead in chat 2026-11-22; rb-101849).

One question about one Bash command string: on Windows, does it RUN ``tail -f /dev/null`` (follow mode, on
/dev/null, with no ``--pid``) as a command?

WHY, MEASURED 2026-11-22 on desktop-host (rb-101849). Agents use ``timeout 300 tail -f /dev/null`` as a
deliberate foreground wait. On Windows a hard kill of the wrapper (a Monitor expiry, TaskStop, a tool timeout,
an interrupt) leaves the child running with no parent. An orphaned ``sleep N`` ends by itself; an orphaned
``tail -f /dev/null`` never does. 200 of them had piled up on the owner desktop (bursts on 2026-11-13 and
2026-11-17), and a kill test on the same box reproduced the orphaning. The same day both foxtrot laptops,
whose agents run inside WSL (Linux), held none, so Linux is not gated: there ``timeout`` keeps bounding its
child.

ALLOWED: ``tail --pid=PID -f /dev/null`` (it ends when PID does, rb-100658); tail on a real file; the words
inside quotes, comments and heredoc bodies that are only written; ``sleep N``; every non-Windows box.

PARSES, DOES NOT TEXT-MATCH: the tokenizer, the simple-command split, the wrapper skip (``timeout 300``,
``nohup``) and the ``bash -c '...'`` descent are _pgrep_pkill_wait_predicate's, imported, so the two wait
gates read a command the same way.

NOT COVERED, stated so a miss is not read as coverage: a tail named through a variable or an alias;
``timeout -s KILL N tail ...`` (the signal name is read as the command word); launchers other than
``setsid`` and ``winpty`` (``sudo -u x tail ...`` is not unwrapped); any form the tokenizer cannot parse.

PLATFORM: ``sys.platform`` (win32, cygwin, msys), unless TAIL_DEVNULL_GATE_PLATFORM is ``windows`` or
``other``; the cheap-exit suite pins it so its rows mean the same thing on every box.

FAIL-OPEN contract (CRITICAL -- do not change without revisiting the trade): any parse or logic error means
no finding. A broken gate is recoverable; a fail-closed gate would block legitimate Bash calls.

OVERRIDE: ``TAIL_DEVNULL_GATE_OVERRIDE="<why>"`` anywhere in the command, as a whole shell word with a
non-empty reason, clears one command.
"""

import os
import sys

try:
    from _pgrep_pkill_wait_predicate import (
        MAX_COMMAND_CHARS,
        _SHELLS,
        _command_word,
        _dash_c_script,
        _simple_commands,
        _strip_redirects,
        _tokenize,
        _without_written_heredocs,
    )
except Exception:  # without the shared tokenizer: no finding, never a broken hook
    _tokenize = None

SOURCE = "rb-101849"
OVERRIDE_TOKEN = "TAIL_DEVNULL_GATE_OVERRIDE"
PLATFORM_ENV = "TAIL_DEVNULL_GATE_PLATFORM"
_UNWRAP = frozenset({"setsid", "winpty"})


def is_windows(environ=None):
    """True on a Windows box (or when TAIL_DEVNULL_GATE_PLATFORM=windows), False elsewhere."""
    forced = (os.environ if environ is None else environ).get(PLATFORM_ENV, "").strip().lower()
    if forced in ("windows", "other"):
        return forced == "windows"
    return sys.platform in ("win32", "cygwin", "msys")


def _follows_devnull(argv):
    """True when a tail argv is in follow mode, names /dev/null, and carries no --pid."""
    follow = pid = devnull = False
    opts = True
    for a in argv:
        if opts and a == "--":
            opts = False
        elif opts and a.startswith("--"):
            if a == "--follow" or a.startswith("--follow="):
                follow = True
            elif a == "--pid" or a.startswith("--pid="):
                pid = True
        elif opts and len(a) > 1 and a.startswith("-"):
            letters = a[1:]
            for i, ch in enumerate(letters):  # -n/-c/-s take a value that may be glued on (-fn5)
                if ch in "ncs":
                    letters = letters[:i]
                    break
            if "f" in letters or "F" in letters:
                follow = True
        elif a == "/dev/null":
            devnull = True
    return follow and devnull and not pid


def _override_reason(tokens):
    for tok in tokens:
        if tok.startswith(OVERRIDE_TOKEN + "="):
            return tok.split("=", 1)[1].strip()
    return ""


def _find(command, depth):
    if not command or not isinstance(command, str) or len(command) > MAX_COMMAND_CHARS or depth > 2:
        return None
    tokens = _tokenize(_without_written_heredocs(command))
    if not tokens:
        return None
    if depth == 0 and _override_reason(tokens):
        return None
    for raw in _simple_commands(tokens):
        cmd = _strip_redirects(raw)
        if not cmd:
            continue
        name, argv = _command_word(cmd)
        while name in _UNWRAP:
            rest = [a for a in argv]
            while rest and rest[0].startswith("-"):
                rest = rest[1:]
            if not rest:
                break
            name, argv = _command_word(rest)
        if name in _SHELLS:
            inner = _dash_c_script(argv)
            if inner:
                hit = _find(inner, depth + 1)
                if hit:
                    return hit
        elif name == "tail" and _follows_devnull(argv):
            return {"source": SOURCE, "command": " ".join(cmd)[:160]}
    return None


def find_violation(command, environ=None):
    """A finding dict when ``command`` runs ``tail -f /dev/null`` on Windows, else None. Every error path is
    None too, because a broken predicate must approve."""
    try:
        if _tokenize is None or not is_windows(environ):
            return None
        return _find(command, 0)
    except Exception:
        return None


def deny_text(finding):
    return (
        "TAIL-DEVNULL-WAIT-GATE (" + SOURCE + "): this call runs `tail -f /dev/null` as a wait, on Windows (`"
        + str(finding.get("command", "")) + "`). On Windows a hard kill of its wrapper (a Monitor expiry, "
        "TaskStop, a tool timeout or an interrupt) leaves that tail running with no parent, and it never ends: "
        "200 had piled up on the owner desktop by 2026-11-22. Wait with a bounded command instead: `sleep N`, "
        "or `timeout N sleep M` (an orphaned sleep ends by itself). To wait for a process, "
        "`tail --pid=PID -f /dev/null` is allowed (it ends when that process does). NOTHING in this call ran, "
        "not even the commands before the tail, so re-run the whole call. One-call override, only if a tail "
        "that never ends really is wanted: put TAIL_DEVNULL_GATE_OVERRIDE=\"<reason>\" in the command as its "
        "own word."
    )
