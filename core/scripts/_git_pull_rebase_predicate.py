#!/usr/bin/env python3
"""Shared predicate for the git-pull-rebase enforcement triad -- THE SINGLE SOURCE OF TRUTH.

Refuses a worker Body running a git REBASE through any of its spellings, naming the
safe alternative (``bash core/scripts/worker-own-merge.sh start``). Filed under
g-378-19153.

WHY THIS EXISTS. On 2026-12-17 two worker Bodies each ran
``git pull --rebase origin main`` on their own checkout. A rebase DROPS merge
commits and gives the surviving commits new shas, so no local branch held the
carrier tip (``refs/workers/<agent>/<sid>``) any more and every carrier push was
refused -- the publish wedge. ``.claude/settings.json`` permissions.deny lists
``Bash(git rebase*)`` but NOT ``git pull --rebase`` / ``git pull -r``, and a deny
glob is best-effort and never verified. This gate is the write-time refusal; the
deny-list entry and ``worker-own-merge.sh`` are the other legs.

MECHANISM CLASS, NOT ONE FLAG (rb-5390 / guard-901 lesson: an enumeration that
names one flag leaks). A rebase can be reached through several mechanisms, so the
predicate decides on the SUBCOMMAND + its options, not on a literal flag string:

  * ``git rebase ...``                     -- a rebase command directly
  * ``git -C <dir> rebase ...``           -- same, with a global option
  * ``git pull --rebase`` / ``-r`` / ``--rebase=<val>``, and any abbreviation git
    accepts (``--reb``, ``--reba``, ``--rebas=true``)
  * a config that makes ``pull`` rebase, on the command line: ``-c pull.rebase``
    (a bare key means true), ``-c pull.rebase=<truthy>``, ``-c branch.<b>.rebase=...``,
    ``--config ...``, ``--config-env=pull.rebase=<VAR>``, ``GIT_CONFIG_KEY_N`` /
    ``GIT_CONFIG_VALUE_N``, ``GIT_CONFIG_PARAMETERS``
  * the same setting made persistent: ``git config [set] [--local|--global|--file F]
    pull.rebase|branch.<b>.rebase <truthy>``, ``branch.autoSetupRebase`` (anything but
    ``never``, which gives every new tracking branch ``rebase = true``)
  * an alias whose body rebases: ``git config alias.up "pull --rebase"``,
    ``git -c alias.up='!git pull --rebase' up``; and an alias defined on the same line
    whose CALL adds the rebase: ``git -c alias.p=pull p --rebase``,
    ``git config alias.p pull && git p -r``
  * ``export``/``declare`` of ``GIT_CONFIG_*`` earlier on the same line
  * git reached through a shell keyword, a group or a wrapper: ``( ... )``,
    ``{ ...; }``, ``if/then/do``, ``$( ... )``, backticks, ``env``, ``command [-p]``,
    ``exec [-a NAME]``, ``sudo``, ``timeout``, ``nohup``, ``time``, ``!``, ``sh -c '...'``,
    ``eval '...'``, and the dashed program ``git-rebase`` / ``git-pull``

A PLAIN ``git pull`` (no rebase token, no rebase config) is APPROVED: it is the
safe path this gate points you to, and refusing it would break the alternative it
recommends. So are reads and unsets of the config keys, and falsy values
(``false``/``no``/``off``/``0``/empty).

OUT OF REACH (a command-text gate cannot see these): a config FILE edited
directly (``echo ... >> .git/config``, an editor, ``GIT_CONFIG_GLOBAL=<file>``), a
script file that runs a rebase, a ``$( ... )`` inside double quotes, and anything set
up by an EARLIER, separate command: an alias to plain ``pull`` saved in one call and run
as ``git p -r`` in a later one, or a variable exported in a previous shell. A call to an
alias is decided only from what the same command line shows.

Imported by git-pull-rebase-gate.py (Layer A, write-time). Keep the logic here,
not inlined in a caller: any later reader of the same corpus must decide the same way.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

OVERRIDE_TOKEN = "GIT_PULL_REBASE_OVERRIDE"

_GIT_NAMES = frozenset({"git", "git.exe"})
# Control operators only — redirections deliberately do NOT split (see the prior-art
# git-hook-bypass-gate.py for why: `git pull > out` is one command).
_SEPARATORS = frozenset({";", ";;", "&&", "||", "|", "|&", "&"})
_HEREDOC_RE = re.compile(r"<<-?\s*([\'\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# git GLOBAL options whose value is a SEPARATE token, so a subcommand scan must skip two.
# Note: `--config` is NOT a valid git global option (git rejects it as unknown); it is
# included here for defense-in-depth so the predicate still denies the shape even though
# the OS would reject it first. The valid long form of `-c` is none — `-c` has no long form.
_GIT_VALUE_OPTS = frozenset({
    "-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path",
    "--config-env", "--super-prefix", "--config",
})
# Values git reads as false for a rebase setting (an empty value is false too).
_FALSY = frozenset({"false", "off", "0", "no", ""})
# Config keys whose truthy value makes `git pull` rebase.
_REBASE_KEY_RE = re.compile(r"^(pull|branch\..+)\.rebase$", re.IGNORECASE)
_AUTOSETUP_KEY = "branch.autosetuprebase"
_CONFIG_KEY_RE = re.compile(r"^GIT_CONFIG_KEY_(\d+)=(.*)$", re.IGNORECASE)
_CONFIG_VALUE_RE = re.compile(r"^GIT_CONFIG_VALUE_(\d+)=(.*)$", re.IGNORECASE)
_CONFIG_PARAMS_PREFIX = "GIT_CONFIG_PARAMETERS="
# Words that may stand before git in a simple command without being the program.
_SHELL_KEYWORDS = frozenset({
    "if", "then", "else", "elif", "do", "while", "until", "!", "time", "{", "}",
    "(", ")", "$", "coproc",
})
# Programs that run the command given after their own options.
_WRAPPERS = frozenset({
    "env", "sudo", "doas", "nice", "ionice", "timeout", "nohup", "stdbuf", "setsid",
    "xargs", "watch", "chronic", "unbuffer", "flock", "exec", "command", "builtin",
})
# Builtins that export assignments to every later command of the same line.
_EXPORTERS = frozenset({"export", "declare", "typeset"})
_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
_NUMBERISH_RE = re.compile(r"^\d+(\.\d+)?[smhd]?$")
# `git config` verbs and options that read or remove rather than set a value.
_CONFIG_READ_VERBS = frozenset({
    "get", "list", "unset", "rename-section", "remove-section", "edit",
})
_CONFIG_READ_OPTS = frozenset({
    "--get", "--get-all", "--get-regexp", "--get-urlmatch", "--get-color",
    "--get-colorbool", "-l", "--list", "--unset", "--unset-all",
    "--rename-section", "--remove-section", "-e", "--edit",
})
_CONFIG_VALUE_OPTS = frozenset({
    "-f", "--file", "--blob", "--type", "--default", "--comment", "--value",
})
# pull's short options whose VALUE is the rest of the cluster (-Xours, -sresolve,
# -Skeyid, -j4). git 2.43 reads `-Sr` as key id r: no rebase.
_PULL_SHORT_VALUE_OPTS = frozenset("XsSj")
_MAX_DEPTH = 5

def _basename_lower(tok: str) -> str:
    try:
        return Path(tok).name.lower()
    except Exception:
        return tok.lower()


def _normalize_lines(command: str) -> str:
    """Make command boundaries explicit BEFORE shlex sees the text. shlex eats a newline as
    whitespace, and its line counter lands a blank line's boundary one token late, which
    glued `git` to the previous line. Quote-aware walk: an UNQUOTED newline (LF, CRLF, lone
    CR) becomes ' ; '; a backslash-newline continuation is deleted so the lines join; an
    unquoted word-leading '#' drops the rest of its line, so an apostrophe in a comment
    cannot unbalance the quotes and approve the whole command. A newline INSIDE quotes is
    message text and is kept verbatim."""
    out: list[str] = []
    quote = ""
    word_start = True
    i, n = 0, len(command)
    while i < n:
        c = command[i]
        nxt = command[i + 1] if i + 1 < n else ""
        if c == "\\" and quote != "'":
            if nxt == "\n":  # continuation: the next line joins this one
                i += 2
                continue
            if nxt == "\r" and command[i + 2:i + 3] == "\n":
                i += 3
                continue
            out.append(c + nxt)  # an escaped char never opens or closes a quote
            word_start = False
            i += 2
            continue
        if quote:
            out.append(c)
            if c == quote:
                quote = ""
            i += 1
            continue
        if c in "'\"":
            quote = c
            out.append(c)
            word_start = False
        elif c in "\r\n":
            i += 2 if (c == "\r" and nxt == "\n") else 1
            out.append(" ; ")
            word_start = True
            continue
        elif c == "#" and word_start:
            while i < n and command[i] not in "\r\n":
                i += 1
            continue
        else:
            out.append(c)
            word_start = c in " \t;&|("
        i += 1
    return "".join(out)


def _tokenize(command: str) -> list[str] | None:
    """Tokenize with SHELL OPERATORS as their own tokens, re-inserting newline command
    boundaries (shlex eats them as whitespace). Ported from git-hook-bypass-gate.py so the
    false-positive surface (prose in -m messages, grep patterns) and the true-positive surface
    (a rebase on its own LINE, after a separator or heredoc) stay pinned the same way."""
    try:
        lex = shlex.shlex(_normalize_lines(command), posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        lex.commenters = ""
        return list(lex)
    except ValueError:
        return None  # unbalanced quotes — out of reach, approve


def _strip_heredoc_bodies(command: str) -> str:
    """Drop heredoc BODIES before tokenization — they are stdin, never argv. FAIL-SAFE on
    ambiguity: an unterminated heredoc strips NOTHING (over-stripping would swallow a real
    rebase on a later line)."""
    if "<<" not in command:
        return command
    lines = command.split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        out.append(line)
        i += 1
        m = _HEREDOC_RE.search(line)
        if not m:
            continue
        delim = m.group(2)
        j = i
        while j < len(lines) and lines[j].strip() != delim:
            j += 1
        if j < len(lines):
            i = j + 1
    return "\n".join(out)


def _split_simple_commands(tokens: list[str]) -> list[list[str]]:
    """Split on control operators AND on the grouping tokens `(` `)` (subshells and
    `$( ... )`), so a git inside a group is a command of its own."""
    cmds: list[list[str]] = []
    cur: list[str] = []
    for tok in tokens:
        if tok in _SEPARATORS or tok in ("(", ")"):
            if cur:
                cmds.append(cur)
            cur = []
        else:
            cur.append(tok)
    if cur:
        cmds.append(cur)
    return cmds


def _git_name(tok: str) -> str | None:
    """'git' for the git program, the subcommand for a dashed program (git-rebase),
    else None."""
    name = _basename_lower(tok)
    if name in _GIT_NAMES:
        return "git"
    if name.startswith("git-") and len(name) > 4:
        return name[4:]
    return None


def _unwrap(cmd: list[str]):
    """Find the git program in a simple command, looking past leading assignments, shell
    keywords and wrapper programs. Returns ("git", assignments, argv) with argv[0] the git
    program, ("script", text) for `sh -c TEXT` / `eval TEXT`, or None."""
    assigns: list[str] = []
    after_wrapper = False
    prev_opt = False
    i = 0
    while i < len(cmd):
        tok = cmd[i]
        if _git_name(tok):
            return ("git", assigns, cmd[i:])
        name = _basename_lower(tok)
        if _ENV_ASSIGN_RE.match(tok):
            assigns.append(tok)
        elif tok in _SHELL_KEYWORDS:
            pass
        elif name in _WRAPPERS:
            after_wrapper = True
        elif name in _SHELLS:
            for j in range(i + 1, len(cmd) - 1):
                if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", cmd[j]):
                    return ("script", cmd[j + 1])
            return None
        elif name == "eval":
            return ("script", " ".join(cmd[i + 1:]))
        elif after_wrapper and (tok.startswith("-") or _NUMBERISH_RE.match(tok) or prev_opt):
            pass  # a wrapper's option, its value, or a duration/count
        else:
            return None
        prev_opt = tok.startswith("-") and "=" not in tok
        i += 1
    return None


def _split_git(argv: list[str]) -> tuple[list[str], str | None, list[str]]:
    """(git global options, subcommand lowercased, the subcommand's own argv)."""
    sub = _git_name(argv[0])
    if sub != "git":
        return [], sub, argv[1:]
    i = 1
    while i < len(argv):
        tok = argv[i]
        if tok in _GIT_VALUE_OPTS:
            i += 2
        elif tok.startswith("-"):
            i += 1
        else:
            return argv[1:i], tok.lower(), argv[i + 1:]
    return argv[1:], None, []


def _kv(text: str) -> tuple[str, str | None]:
    """'key=value' -> (key, value); a bare 'key' -> (key, None), which git reads as true."""
    key, sep, val = text.partition("=")
    return key, (val if sep else None)


def _cli_settings(globals_: list[str]) -> list[tuple[str, str | None, str]]:
    """(key, value, how) for each config set among git's global options. --config-env's
    value comes from the environment, so it is unknown here (None)."""
    out = []
    for i, tok in enumerate(globals_):
        nxt = globals_[i + 1] if i + 1 < len(globals_) else None
        if tok in ("-c", "--config") and nxt is not None:
            out.append((*_kv(nxt), f"{tok} {nxt}"))
        elif tok.startswith("--config="):
            out.append((*_kv(tok[len("--config="):]), tok))
        elif tok == "--config-env" and nxt is not None:
            out.append((_kv(nxt)[0], None, f"{tok} {nxt}"))
        elif tok.startswith("--config-env="):
            out.append((_kv(tok[len("--config-env="):])[0], None, tok))
        elif tok.startswith("-c") and len(tok) > 2 and not tok.startswith("--"):
            out.append((*_kv(tok[2:].lstrip("=")), tok))
    return out


def _env_settings(assigns: list[str]) -> list[tuple[str, str | None, str]]:
    """(key, value, how) for each config set by GIT_CONFIG_KEY_N / GIT_CONFIG_VALUE_N /
    GIT_CONFIG_PARAMETERS assignments in front of the command."""
    values = {}
    for tok in assigns:
        m = _CONFIG_VALUE_RE.match(tok)
        if m:
            values[m.group(1)] = m.group(2)
    out = []
    for tok in assigns:
        m = _CONFIG_KEY_RE.match(tok)
        if m:
            key, val = _kv(m.group(2))
            if val is None:
                val = values.get(m.group(1))
            out.append((key, val, tok.split("=", 1)[0]))
        elif tok.upper().startswith(_CONFIG_PARAMS_PREFIX):
            try:
                items = shlex.split(tok[len(_CONFIG_PARAMS_PREFIX):])
            except ValueError:
                items = []
            for item in items:
                out.append((*_kv(item), "GIT_CONFIG_PARAMETERS"))
    return out


def _setting_rebases(key: str, val: str | None, on_pull: bool, depth: int) -> bool:
    """True when this config setting makes a rebase happen.
    on_pull: the setting governs a `git pull` (on this command line, or persisted by
    `git config` for every later pull). autoSetupRebase and aliases act on any command."""
    k = key.strip().lower()
    if _REBASE_KEY_RE.match(k):
        return on_pull and (val is None or val.strip().lower() not in _FALSY)
    if k == _AUTOSETUP_KEY:
        return val is None or val.strip().lower() != "never"
    if k.startswith("alias."):
        if val is None:
            return True  # value from the environment: cannot be read here
        body = val.strip()
        body = body[1:] if body.startswith("!") else "git " + body
        return decide(body, _depth=depth + 1) is not None
    return False


def _pull_rebase_flag(sub_argv: list[str]) -> str | None:
    """A rebase requested on `git pull` by its own flag: --rebase, any abbreviation git
    accepts (--reb, --reba, --rebas), with or without =<truthy>, or a short cluster
    containing `r` (-r, -pr). Scans the pull subcommand's OWN argv, so a `rebase` word in
    a pull --grep message is safe."""
    for tok in sub_argv:
        if tok == "--":
            break
        if tok.startswith("--"):
            name, sep, val = tok[2:].partition("=")
            # --re is ambiguous with --refmap, so git needs at least --reb.
            if len(name) >= 3 and "rebase".startswith(name.lower()):
                if sep and val.strip().lower() in _FALSY:
                    continue
                return f"git pull {tok}"
            continue
        # short cluster: -r, -pr, -fr, ... (a lone '-' is stdin, ignore). Stop at an
        # option whose value is glued on: -Xrenormalize is -X renormalize, not -r.
        if re.fullmatch(r"-[A-Za-z0-9]+", tok):
            for ch in tok[1:]:
                if ch in _PULL_SHORT_VALUE_OPTS:
                    break  # the rest of the cluster is this option's VALUE
                if ch == "r":
                    return f"git pull {tok} (short cluster with r = --rebase)"
    return None


def _config_write(sub_argv: list[str], depth: int) -> str | None:
    """`git config [set] [opts] <key> <value>` persisting a setting that makes a rebase
    happen. Reads (`--get`, `get`, a key with no value) and unsets pass."""
    positionals = []
    i = 0
    while i < len(sub_argv):
        tok = sub_argv[i]
        if tok in _CONFIG_READ_OPTS:
            return None
        if tok in _CONFIG_VALUE_OPTS:
            i += 2
            continue
        if not tok.startswith("-"):
            positionals.append(tok)
        i += 1
    if positionals and positionals[0].lower() == "set":
        positionals = positionals[1:]
    elif positionals and positionals[0].lower() in _CONFIG_READ_VERBS:
        return None
    if len(positionals) < 2:
        return None
    key, val = positionals[0], positionals[1]
    if _setting_rebases(key, val, on_pull=True, depth=depth):
        return f"git config {key} {val} -- persists a setting that makes git rebase"
    return None


def _alias_defs(argv: list[str]) -> dict[str, str]:
    """Aliases this command persists (`git config [set] [opts] alias.X BODY`), so a later
    `git X ...` on the same line can be expanded."""
    globals_, sub, sub_argv = _split_git(argv)
    if sub != "config":
        return {}
    pos = []
    i = 0
    while i < len(sub_argv):
        tok = sub_argv[i]
        if tok in _CONFIG_READ_OPTS:
            return {}
        if tok in _CONFIG_VALUE_OPTS:
            i += 2
            continue
        if not tok.startswith("-"):
            pos.append(tok)
        i += 1
    if pos and pos[0].lower() == "set":
        pos = pos[1:]
    if len(pos) >= 2 and pos[0].lower().startswith("alias."):
        return {pos[0][6:].lower(): pos[1]}
    return {}


def _check(assigns: list[str], argv: list[str], aliases: dict[str, str],
           depth: int) -> str | None:
    """Decide one git invocation. aliases: aliases defined earlier on the same line."""
    if depth > _MAX_DEPTH:
        return None
    globals_, sub, sub_argv = _split_git(argv)
    if sub is None:
        return None

    # Form 1: a rebase command directly (git rebase, git -C dir rebase, git-rebase)
    if sub == "rebase":
        return "git rebase — a rebase command"

    # Form 2: pull --rebase / -r / --rebase=<val> / --reb...
    if sub == "pull":
        flag = _pull_rebase_flag(sub_argv)
        if flag:
            return flag

    # Forms 3-4: a setting on this command line (-c, --config, --config-env,
    # GIT_CONFIG_*) that makes this pull rebase, sets autoSetupRebase, or defines an
    # alias that rebases
    local = dict(aliases)
    for key, val, how in _cli_settings(globals_) + _env_settings(assigns):
        if _setting_rebases(key, val, on_pull=(sub == "pull"), depth=depth):
            return f"git {sub} via {how} -- a setting that makes git rebase"
        if key.lower().startswith("alias.") and val is not None:
            local[key[6:].lower()] = val

    # Form 5: the same setting persisted for later commands
    if sub == "config":
        return _config_write(sub_argv, depth)

    # Form 6: an alias known on this line, expanded with the arguments given at the call
    # (`git -c alias.p=pull p --rebase`): the body alone may be harmless.
    body = local.get(sub)
    if body is not None:
        body = body.strip()
        if body.startswith("!"):
            text = body[1:] + " " + " ".join(shlex.quote(a) for a in sub_argv)
            reason = decide(text, _depth=depth + 1)
        else:
            try:
                expanded = shlex.split(body)
            except ValueError:
                return None
            local.pop(sub)
            reason = _check(assigns, [argv[0], *globals_, *expanded, *sub_argv],
                            local, depth + 1)
        if reason:
            return f"git {sub} (alias for {body!r}): {reason}"
    return None


def decide(command_text: str, _depth: int = 0) -> str | None:
    """Return a human-readable REASON to refuse, or None to allow.

    Pure: no I/O, no clock, no cwd. NEVER raises: an unparseable line returns None (approve),
    because the gate fails open.
    """
    if not command_text or "git" not in command_text or _depth > _MAX_DEPTH:
        return None  # cheap prefilter
    command_text = _strip_heredoc_bodies(command_text)
    # A backtick substitution is a command of its own. Inside quotes the swap stays
    # inside the same quoted token, so prose in a -m message is untouched.
    command_text = command_text.replace("`", " ; ")
    tokens = _tokenize(command_text)
    if not tokens:
        return None

    exported: list[str] = []      # `export VAR=...` carried to later commands
    aliases: dict[str, str] = {}   # `git config alias.X BODY` carried to later commands
    for cmd in _split_simple_commands(tokens):
        if cmd[0] in _EXPORTERS:
            exported += [t for t in cmd[1:] if _ENV_ASSIGN_RE.match(t)]
            continue
        found = _unwrap(cmd)
        if found is None:
            continue
        if found[0] == "script":
            reason = decide(found[1], _depth=_depth + 1)
            if reason:
                return reason
            continue
        _, assigns, argv = found
        reason = _check(exported + assigns, argv, aliases, _depth)
        if reason:
            return reason
        aliases.update(_alias_defs(argv))

    return None
