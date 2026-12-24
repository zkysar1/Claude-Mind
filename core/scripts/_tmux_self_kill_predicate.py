#!/usr/bin/env python3
"""Shared predicate for the tmux-self-kill enforcement triad -- THE SINGLE SOURCE OF TRUTH.

Refuses a shell command that ends a tmux server, session, window or pane without
naming which server it means. tmux takes its server from $TMUX before it reads
TMUX_TMPDIR, so from inside a tmux pane a bare `tmux kill-server` ends the server
the agent itself runs in. An agent died to exactly that on 2026-12-11 while it
reproduced a harness bug with a throwaway tmux. The same holds for kill-session,
kill-window and kill-pane with no -t target (each ends the current one, which is
the agent's own) or with -a (each ends all but one), and for killing tmux by
process name (pkill/killall, or pgrep/pidof feeding kill), which ends every
server on the box.

ALLOWED: a tmux command that names its server with -L <name> or -S <path> (the
agent started that server, so it may end it); kill-session/-window/-pane with an
explicit -t target and no -a; a process-name kill whose pattern names a -L/-S
server; quoted text (a grep pattern, an ssh command for another host); and any
command carrying the override token.

Imported by BOTH tmux-self-kill-gate.py (Layer A, write-time) and
tmux-self-kill-audit.py (Layer C, detective). Do NOT inline this logic in either
caller: a gate and a detective that disagree each report the corpus clean for a
different half of it.

Filed under g-378-18151.
"""

from __future__ import annotations

import re
import shlex

OVERRIDE_TOKEN = "TMUX_SELF_KILL_OVERRIDE"

_PUNCT = set("();<>|&")
_TMUX_VALUE_OPTS = set("cfLST")  # tmux global options that take a value
_SERVER_OPTS = set("LS")  # the two that name a server
_NAMES_SERVER = re.compile(r"-[LS]")
_SHELLS = ("bash", "sh", "zsh", "dash", "script")

_FIX = (
    "Run throwaway tmux on a private server and end only that one: "
    "`tmux -L scratch-$$ new-session -d ...`, then `tmux -L scratch-$$ kill-server`. "
    "To reproduce an agent harness's interactive behaviour, use its one-shot "
    "non-interactive mode instead of a pseudo-terminal: it starts no tmux at all. "
    f"If this kill is genuinely meant, put {OVERRIDE_TOKEN}=<why> in the command."
)

_PROC_REASON = (
    "tmux-self-kill: this kills tmux by process name, which ends every tmux server "
    "on the box, the one this agent runs in included. End only a server you started, "
    "by name: `tmux -L <name> kill-server`, or match its -L/-S name in the pattern. "
    + _FIX
)


def _is(sub: str, full: str, min_len: int, aliases: tuple = ()) -> bool:
    """tmux accepts any unambiguous prefix of a command, and a few aliases."""
    return sub in aliases or (len(sub) >= min_len and full.startswith(sub))


def _kind(sub: str):
    if _is(sub, "kill-server", 8):
        return "server"
    if _is(sub, "kill-session", 8):
        return "session"
    if _is(sub, "kill-window", 6, ("killw",)):
        return "window"
    if _is(sub, "kill-pane", 6, ("killp",)):
        return "pane"
    return None


def _args(toks: list, i: int) -> list:
    """The words after toks[i], up to the next shell operator."""
    out = []
    for t in toks[i + 1:]:
        if t and all(c in _PUNCT for c in t):
            break
        out.append(t)
    return out


def _tmux(args: list):
    """Reason to refuse one tmux invocation (its words after `tmux`), or None."""
    i = 0
    while i < len(args):
        t = args[i]
        if t == "--":
            i += 1
            break
        if len(t) < 2 or not t.startswith("-"):
            break
        for j, ch in enumerate(t[1:], start=1):
            if ch in _TMUX_VALUE_OPTS:
                if ch in _SERVER_OPTS:
                    return None  # a named server: the agent's own choice
                if j == len(t) - 1:
                    i += 1  # the option's value is the next word
                break
        i += 1
    if i >= len(args):
        return None
    sub = args[i]
    kind = _kind(sub)
    if kind is None:
        return None
    if kind == "server":
        return (
            f"tmux-self-kill: `tmux {sub}` names no server, so it ends the tmux server "
            "this agent itself runs in: tmux reads $TMUX before TMUX_TMPDIR, and from "
            "inside a pane that is your own server. An agent died to exactly this on "
            "2026-12-11. " + _FIX
        )
    has_t = has_a = False
    k = i + 1
    while k < len(args):
        t = args[k]
        if t == "--" or len(t) < 2 or not t.startswith("-"):
            break
        for j, ch in enumerate(t[1:], start=1):
            if ch == "t":
                has_t = True
                if j == len(t) - 1:
                    k += 1  # the -t value
                break
            if ch == "a":
                has_a = True
        k += 1
    if has_t and not has_a:
        return None
    why = (
        f"with -a it ends every {kind} but one, on a server you did not name"
        if has_a
        else f"with no -t target it ends the current {kind}, which is this agent's own"
    )
    return (
        f"tmux-self-kill: `tmux {sub}` names no server, and {why}: tmux reads $TMUX "
        "before TMUX_TMPDIR, so from inside a pane the current server, session, window "
        "and pane are yours. " + _FIX
    )


def _bare_tmux_pattern(args: list) -> bool:
    return any(
        "tmux" in a and not _NAMES_SERVER.search(a)
        for a in args
        if not a.startswith("-")
    )


def _scan(toks: list):
    feeds_kill = False
    for i, t in enumerate(toks):
        base = t.rsplit("/", 1)[-1]
        if base == "tmux" and "=" not in t:  # `ExecStop=/usr/bin/tmux ...` is a unit setting
            reason = _tmux(_args(toks, i))
            if reason:
                return reason
        elif base in ("pkill", "killall"):
            if _bare_tmux_pattern(_args(toks, i)):
                return _PROC_REASON
        elif base in ("pgrep", "pidof"):
            if _bare_tmux_pattern(_args(toks, i)):
                feeds_kill = True
        elif base in _SHELLS:
            a = _args(toks, i)
            for k, w in enumerate(a[:-1]):
                if w.startswith("-") and not w.startswith("--") and w.endswith("c"):
                    reason = decide(a[k + 1])  # the command string a shell will run
                    if reason:
                        return reason
                    break
        elif base == "eval":
            reason = decide(" ".join(_args(toks, i)))
            if reason:
                return reason
    if feeds_kill and any(t.rsplit("/", 1)[-1] == "kill" for t in toks):
        return _PROC_REASON
    return None


def decide(payload_text: str) -> str | None:
    """Return a human-readable REASON to refuse, or None to allow.

    Pure (no I/O, no clock, no cwd) and never raises: any input it cannot parse is
    allowed, line by line, because the gate fails open by contract.
    """
    try:
        if not isinstance(payload_text, str) or "tmux" not in payload_text:
            return None
        if OVERRIDE_TOKEN in payload_text:
            return None
        for line in payload_text.replace("\\\n", " ").split("\n"):
            if "tmux" not in line:
                continue
            try:
                lex = shlex.shlex(line, posix=True, punctuation_chars=True)
                lex.whitespace_split = True
                toks = [w.strip("`") for w in lex]
            except ValueError:
                continue  # unbalanced quotes on this line: not ours to judge
            reason = _scan(toks)
            if reason:
                return reason
        return None
    except Exception:
        return None
