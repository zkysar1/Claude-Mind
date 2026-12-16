#!/usr/bin/env python3
"""Shared bash resolver for Python scripts that shell out to .sh wrappers.

On Windows, ``subprocess.run(['bash', '<script.sh>'])`` resolves to the WSL
bash stub in ``C:\\Windows\\System32`` — CreateProcess's search order hits
SYSTEM32 before PATH, so the WSL stub wins even though ``shutil.which('bash')``
reports Git Bash. WSL bash reads repo paths under ``/mnt/c/`` and fails with
rc=127 on a Windows-side ``C:/...`` script path. The failure is silent at most
callsites (``except Exception: pass`` or no rc check), manufacturing false
"success" reports.

This module pins a usable bash once at import (preferring ``MIND_SHELL``, then
Git Bash) and exposes it as the ``BASH`` constant. ``bash_cmd()`` builds the
argv for ``subprocess.run`` and ALSO enforces the ``.as_posix()`` script-path
convention so callers never pass a ``str(WindowsPath)`` whose backslashes bash
silently strips.

Patterns:
    from _runtime_bash import BASH, bash_cmd
    subprocess.run(bash_cmd("core/scripts/world-cat.sh", "file.json"),
                   capture_output=True, text=True)
    # or, when constructing argv by hand:
    subprocess.run([BASH, Path(script).as_posix(), *args], ...)

Lineage: extracted from verify-pseudocode-scripts.py:_resolve_bash (g-115-900);
audit matrix agents/zeta/reports/g-115-863-bash-subprocess-audit.md; root cause
g-115-789; rb-577 (two-layer defense); guard-580 (resolve to Git Bash, not WSL);
guard-581 (.as_posix() script paths). Upstream half of the fix is the
MIND_SHELL auto-detect in core/scripts/_paths.sh:133-150 — this is the
downstream half for Python-native subprocess callsites that bypass _paths.sh.
"""
from __future__ import annotations

import os
import re
import shutil
import string
import subprocess
import sys
from pathlib import Path


def resolve_bash() -> str:
    """Return a usable bash, avoiding the System32 WSL stub on Windows.

    Resolution order:
      1. ``MIND_SHELL`` env var (set by ``_paths.sh`` when sourced) if it
         points at an existing file.
      2. Known Git Bash install locations on Windows.
      3. ``shutil.which('bash')`` (honors PATH), then bare ``'bash'``.

    The bare-``'bash'`` fallback is the last resort only; it re-triggers the
    SYSTEM32 search and should never be hit on a configured Windows host.
    """
    env_shell = os.environ.get("MIND_SHELL")
    if env_shell and Path(env_shell).exists():
        return env_shell
    if sys.platform == "win32":
        # Prefer Git\bin\bash.exe (login-launcher) over Git\usr\bin\bash.exe
        # (raw MSYS binary). rb-1472 (2026-06-06): when spawned by a
        # Windows-process parent whose PATH lacks Git's usr/bin (daemon started
        # without a shell env; a script run from cmd.exe/PowerShell), the raw
        # usr/bin/bash.exe does NOT self-configure its PATH, so coreutils
        # (dirname, sed, tr) are "command not found" and any wrapper computing
        # SCRIPT_DIR via $(cd "$(dirname …)" && pwd) mis-resolves -> nested
        # `bash $SCRIPT_DIR/sub.sh` rc=127. bin/bash.exe sources the MSYS
        # profile and rebuilds PATH, so coreutils always resolve. Matches the
        # _bash_helpers.py and infra-health.py (gold-standard) ordering.
        for candidate in (
            r"C:\Program Files\Git\bin\bash.exe",
            r"C:\Program Files (x86)\Git\bin\bash.exe",
            r"C:\Program Files\Git\usr\bin\bash.exe",
            r"C:\Program Files (x86)\Git\usr\bin\bash.exe",
        ):
            if Path(candidate).exists():
                return candidate
    return shutil.which("bash") or "bash"


# Computed once at import — identical to the MIND_SHELL convention _paths.sh
# exports. Import this constant rather than calling resolve_bash() per call.
BASH = resolve_bash()


# --- win32 argv-corruption guard (, guard-5633) -------------------
# On Windows the MSYS runtime re-processes the raw command line (quote handling
# plus glob/brace expansion) before handing argv to the program. Python's
# subprocess.list2cmdline only wraps an argument in quotes when it contains
# WHITESPACE, so a whitespace-free argument carrying quotes or braces reaches
# that re-processing unprotected and is silently altered.
#
# Two distinct failure modes, both measured 2026-08-31 with an argv-echo script:
#   quotes  -> argv TRUNCATION. '{"title":"probe"}' collapsed argc to 1-2 and
#              EVERY FOLLOWING ARGUMENT WAS LOST.
#   braces  -> value MANGLING, argc usually preserved: '{a:b}' arrives as
#              'a:b', 'a{b}c' as 'abc'; and '{a,b}' brace-EXPANDS into TWO
#              arguments, so argc GROWS.
#
# What made this expensive: the program then reports a DIFFERENT argument as
# missing than the one that was corrupted (observed: "ERROR: Missing --reason"
# when --inject-goal was the mangled flag), and the same command run by hand
# succeeds because an interactive shell quotes for itself. Hand-works/harness-
# fails plus a wrong-flag error is the fingerprint, and it cost a full
# investigation before the mechanism was found.
#
# Predicate measured over 25 shapes: 0 false positives, 0 false negatives.
# Whitespace is protective for BOTH classes (Python quotes those), so it is
# checked first. Backslash, backtick, $VAR, ; | & ( ) > and a non-matching *
# all survive unquoted and are deliberately NOT flagged -- flagging them would
# be the over-broad predicate guard-2860 warns against.
#
# A THIRD class lives on the quoted side (, measured 2026-09-29 over
# 14 shapes, 0 false positives, 0 false negatives): inside the quotes that
# list2cmdline adds, MSYS collapses each backslash PAIR to one, silently, rc=0
# ('a\\b c' arrives as 'a\b c', '\\srv\my share' as '\srv\my share').
# list2cmdline doubles only a run that ends the value or precedes a double
# quote, and those arrive intact, so only a run of two or more followed by some
# other character is flagged. A single backslash survives quoted as well.
_WIN_ARG_UNSAFE = "\"'{}"
_WIN_QUOTED_BACKSLASH_RUN = re.compile(r'\\{2,}(?=[^"\\])')

# A FOURTH class is LENGTH (, measured on ZDS 2026-09-28): MSYS globs
# every word that holds whitespace (list2cmdline quoted it), one of
# ? * [ " ' ( ) { }, or a leading ~, and the glob cuts that word to 8,186
# CHARACTERS with argc unchanged and rc=0. A plain word with none of those
# arrived whole at 12,000, and the same value sent on stdin arrived whole.
_WIN_GLOB_CUT_LEN = 8186
_WIN_GLOBBED_WORD = re.compile(r"[\s?*\[\"'(){}]")


def _win_arg_truncated(value: str) -> bool:
    """True when the MSYS glob would cut this argument to 8,186 characters."""
    return len(value) > _WIN_GLOB_CUT_LEN and (
        value.startswith("~") or bool(_WIN_GLOBBED_WORD.search(value)))


def _win_arg_corrupts(value: str) -> bool:
    """True when Windows will silently alter this argument in transit."""
    if _win_arg_truncated(value):
        return True
    if any(ch.isspace() for ch in value):
        # list2cmdline quotes it: measured safe for quotes and braces, not for a backslash run
        return bool(_WIN_QUOTED_BACKSLASH_RUN.search(value))
    return any(ch in value for ch in _WIN_ARG_UNSAFE)


# --- the transport () ----------------------------------------------
# bash_cmd carries an argument list holding any class above instead of refusing
# it: every argument goes as plain ASCII, each byte outside _WIN_LITERAL written
# \xHH, and _WIN_DECODE_STUB (one line of bash builtins) turns them back and
# execs the script. Such a word has no whitespace, quote, brace, glob character
# or leading ~, so list2cmdline does not quote it and MSYS neither re-parses,
# globs nor cuts it. The stub decodes only the first $1 words, so an argument a
# caller appends to the returned list arrives as it would without the stub.
# Measured 2026-12-08 (Windows 10, Git Bash): 29 shapes of every class arrive
# byte for byte; the same list sent plain arrives as 2 arguments.
_WIN_LITERAL = frozenset(string.ascii_letters + string.digits + "-_./:,=+")
_WIN_DECODE_STUB = ('n=$1; s=$2; shift 2; a=(); for x in "${@:1:n}"; do printf -v v %b "$x"; '
                    'a+=("$v"); done; exec "$BASH" "$s" "${a[@]}" "${@:n+1}"')
_WIN_CMDLINE_MAX = 32767  # CreateProcess command-line limit, terminating NUL included


def _win_encode(value: str) -> str:
    """The plain ASCII word that _WIN_DECODE_STUB turns back into ``value``."""
    return "".join(
        c if c in _WIN_LITERAL else "".join("\\x%02x" % b for b in c.encode("utf-8", "surrogatepass"))
        for c in value)


def bash_cmd(script, *args) -> "list[str]":
    """Build a ``subprocess.run`` argv that invokes a ``.sh`` wrapper safely.

    Prepends the resolved ``BASH`` (guard-580 — never the System32 WSL stub)
    and passes the script path via ``Path(script).as_posix()`` (guard-581 —
    ``str(WindowsPath)`` yields backslash separators that bash treats as escape
    introducers and strips, silently producing a nonexistent path). Extra args
    are stringified and passed through.

    On win32 ONLY, when Windows would corrupt one of them in transit (see the
    guard above), the argv runs ``_WIN_DECODE_STUB``, which hands the script
    every argument byte for byte: ``[BASH, "-c", stub, "bash_cmd", count,
    script, <encoded args>]``. Raises ``ValueError`` only when that command line
    is longer than Windows takes. ``MIND_BASH_ALLOW_UNSAFE_ARGS`` passes the
    arguments plain, for a caller that wants Windows to re-process them. This is
    a no-op on Linux/macOS, where the argv list is delivered to execve
    untouched. The script path itself is not checked — ``as_posix()`` output is
    the established contract (guard-581).

    The caller keeps its own ``subprocess.run`` kwargs (``capture_output``,
    ``text``, ``input``, ``cwd``, ``env``, ``timeout``, …).
    """
    argv = [str(a) for a in args]
    path = Path(script).as_posix()
    if (sys.platform != "win32" or os.environ.get("MIND_BASH_ALLOW_UNSAFE_ARGS")
            or not any(_win_arg_corrupts(a) for a in argv)):
        return [BASH, path, *argv]
    cmd = [BASH, "-c", _WIN_DECODE_STUB, "bash_cmd", str(len(argv)), path, *map(_win_encode, argv)]
    length = len(subprocess.list2cmdline(cmd))
    if length >= _WIN_CMDLINE_MAX:
        raise ValueError(
            "bash_cmd: these arguments make a command line of %d characters; Windows takes under %d.\n"
            "  Pass the large value on STDIN (subprocess.run(..., input=payload), the house convention\n"
            "  for JSON, guard-2037) or write it to a file and pass the path. Detail: guard-5633, g-115-4284."
            % (length, _WIN_CMDLINE_MAX))
    return cmd
