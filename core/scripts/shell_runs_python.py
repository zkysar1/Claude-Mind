"""shell_runs_python -- guard-156 and guard-350 as a PreToolUse[Bash] check.

A shell handed a Python source file does not run Python. It reads the file as a shell
script, one command at a time, and stops at the first syntax error. Before that point it
executes every backtick span and every dollar-paren substitution that sits inside a
double-quoted word, and a Python module docstring is exactly that: the opening three
quotes read as an empty string plus an open double quote. So running bash on a module
executes whatever command the docstring writer put between backticks, with the Body's
own working directory and rights.

Measured, three incidents of one shape (g-115-14909, g-115-14382, rb-13113):
  2026-10-11  a Body ran bash on pending-agents.py; bash read the docstring as a command
  2026-11-06  a Body ran bash on domain-suite-gate.py --help; a docstring span started an
              unpinned pytest run that lasted 134 s
  2026-11-12  a Body ran bash on destructive_op_gate.py --help; a docstring span held a
              find with -delete and no path, which deleted the whole Mind checkout of that
              box (recovered from a sibling box)
guard-156 (2026-04-18) and guard-350 both said never to run bash on a .py file. They are
retrieved by what a Body is working on, not by the command it is about to type, so they
did not stop any of the three. This module is the check that sees the command.

WHAT IT REFUSES. A simple command whose program is bash, sh, dash, zsh or ksh and whose
first operand (after options) ends in .py, or whose program is the source or dot builtin
with a .py operand. A shell given a string to run (the c option) or told to read its
program from stdin (the s option) has no file operand and is left alone. The command text
is walked with the same parser destructive_op_gate uses, so a mention inside quoted text,
a commit message or a heredoc body that is data is never read as a command, while a
substitution, a nested shell string and a heredoc fed to a shell are.

NO OVERRIDE. A shell cannot run Python, so there is no legitimate call to carve out; the
refusal names the working invocation instead.

NOT COVERED (g-115-14909), so a pass is not read as total coverage: a .py file with no shebang
and the executable bit run directly (the shell then falls back to reading it as a script;
one such file is tracked at the time of writing), a program that reaches a shell through
xargs, find with exec, a container exec or any wrapper this parser does not unwrap, and a
file with another extension that holds Python.

Fail open on every internal fault: an import error, a parse error or an unexpected shape
approves the command. A broken gate is recoverable; a fail-closed one stalls every loop.

Deny text is built by concatenation, never str.format (guard-3803). This docstring holds
no backtick, no dollar sign and no double quote on purpose: it is itself a Python file.

Reference: core/config/conventions/python-invocation.md (rule 6)
"""
from __future__ import annotations

import os
import re
import types

SHELLS = frozenset({"bash", "sh", "dash", "zsh", "ksh"})
SOURCE_BUILTINS = frozenset({"source", "."})
# options of a shell that consume the next word as their value
SHELL_VALUE_OPTS = frozenset({"-o", "+o", "-O", "+O", "--rcfile", "--init-file"})

# Cheap reject, applied to the decoded command before any parsing: a shell word, then
# anything that is not a command separator, then a word ending in .py. A superset of what
# find() reports (every report starts with a shell word and ends in a .py operand with no
# separator between them), so a miss here is never a skipped refusal. The wrapper and the
# hook registry carry a matching needle on the raw payload for the same reason.
_PREFILTER = re.compile(
    r"(?<![\w.-])(?:(?:ba|z|da|k)?sh|source|\.)(?![\w-])[^|;&]*\.(?i:py)(?![\w])"
)
_PY_SUFFIX = re.compile(r"\.py$", re.I)


def _base(word):
    """Program name of a command word: no directory, no .exe suffix."""
    return re.sub(r"\.exe$", "", os.path.basename(word), flags=re.I)


def operand(words):
    """The file a shell (or the source builtin) would run: the first non-option argument.
    None when there is none, or when the shell is given a string (c) or told to read its
    program from stdin (s), whose later words are positional parameters, not a file."""
    if not words:
        return None
    base = _base(words[0])
    if base in SOURCE_BUILTINS:
        return words[1] if len(words) > 1 else None
    if base not in SHELLS:
        return None
    i, n = 1, len(words)
    while i < n:
        w = words[i]
        if w == "--":
            i += 1
            break
        if w in SHELL_VALUE_OPTS:
            i += 2
            continue
        if len(w) > 1 and w[0] in "-+":
            if w[0] == "-" and w[1] != "-":
                cluster = w[1:]
                if "c" in cluster or "s" in cluster:
                    return None
                if cluster[-1] in "oO":  # a cluster ending in o or O takes the next word
                    i += 2
                    continue
            i += 1
            continue
        break
    return words[i] if i < n else None


def find(command):
    """[(program, file)] for every simple command in the given command text that hands a
    shell a Python source file. Never raises; any fault reads as no finding."""
    try:
        if not isinstance(command, str) or not _PREFILTER.search(command):
            return []
        import destructive_op_gate as dog

        cmds, created, notes = [], [], []
        ctx = types.SimpleNamespace(win=False, registry={})
        dog._walk(command, {}, "/", 0, False, cmds, created, ctx, notes)
        hits, seen = [], set()
        for c in cmds:
            op = operand(c.words)
            if op is None:
                continue
            if any(_PY_SUFFIX.search(e) for e in dog._expand(op, c.env)):
                key = (_base(c.words[0]), op)
                if key not in seen:
                    seen.add(key)
                    hits.append(key)
        return hits
    except Exception:
        return []


def wrapper_for(path, cwd=""):
    """A sibling .sh wrapper of the refused file, when the file is a literal path and the
    wrapper exists; else None. Naming it makes the fix one copy away."""
    try:
        if "$" in path or "\x00" in path or not _PY_SUFFIX.search(path):
            return None
        cand = path[:-3] + ".sh"
        for base in (cwd, ""):
            full = cand if os.path.isabs(cand) or not base else os.path.join(base, cand)
            if os.path.isfile(full):
                return cand
        return None
    except Exception:
        return None


def refusal(hits, cwd=""):
    """The deny text for the first finding. Concatenation only (guard-3803)."""
    prog, path = hits[0]
    shown = path.replace("\x00", "?")
    wrapper = wrapper_for(path, cwd)
    text = (
        "shell run on a Python file refused: " + prog + " " + shown + ". Nothing in this "
        "command ran: a refused Bash call is refused whole, so re-check any earlier step "
        "of it before relying on it.\n\n"
        "A shell cannot run Python. It reads the .py file as a shell script and executes "
        "every backtick span and dollar-paren substitution in the double-quoted text above "
        "the first open parenthesis, which in a module is its docstring, before it stops "
        "at a syntax error. A Body doing exactly this ran a pathless find with -delete "
        "from a docstring and deleted its whole Mind checkout (2026-11-12, g-115-14909); "
        "another started an unpinned test suite (2026-11-06, g-115-14382). guard-156 and "
        "guard-350 forbid it and did not stop either.\n\n"
        "Use instead: py -3 " + shown + " <args>"
    )
    if wrapper:
        text += ", or its wrapper: bash " + wrapper + " <args>"
    text += (
        ". A .py file is always run by the Python launcher or through its .sh wrapper "
        "(core/config/conventions/python-invocation.md). If the file has no wrapper and "
        "py -3 is not available on this host, file the gap with aspirations-add-goal.sh "
        "and continue with the goal."
    )
    return text
