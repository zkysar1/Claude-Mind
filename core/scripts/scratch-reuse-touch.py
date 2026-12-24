#!/usr/bin/env python3
"""scratch-reuse-touch.py -- a read or run of a scratch entry counts as use ().

PostToolUse hook for Read, Grep and Bash (matcher and needles in core/config/hook-registry.json).
When the call READS or RUNS an existing top-level entry of an agent's scratch home, the entry is
touched, so session-scratch-sweep.py sees it as used and its idle clock restarts. The entries are
agents/<agent>/temp/scratch/<SID>/<entry> and a loose file directly in temp/scratch. A read leaves
no mark the sweep looks at (it ages an entry by mtime and ctime, never atime), which is how a
session's reread of a week-old entry used to be swept as idle (g-378-18076).

COUNTS: Read's file_path and Grep's path; in a Bash command, a path the command reads or runs (cat,
head, python3 run.py, bash run.sh, a cd into it). DOES NOT: a write (a redirect, tee, rm, mkdir,
touch, sed -i, a copy into it: those move the clock themselves), a listing (ls, stat, find, du,
test), a path that is only text in inline code (python3 -c, a heredoc body), Glob. bash_op() is
the classifier the g-378-18076 audit used to count reuse in transcripts, with two repairs the audit
never needed: a `bash -c '<cmd>'` string is judged by <cmd>, and a copy's operands are told apart
past the entry name.

Either separator spells a path: a Windows tool call sends backslashed paths (g-378-18819).

CANNOT SEE a path built in a shell variable ($MIND_SID and $MIND_AGENT are resolved, no other),
after a cd or inside a script; and a read through the REPL's own file
helper is no tool call at all. Reuse it misses is swept as before, so this is a floor (g-378-18312).

Both harnesses the dispatcher serves feed a hook the same payload (hook-dispatcher.md), so the one
registry entry covers every Body. Fail-open: any fact it cannot read means "touch nothing"; silent;
exit 0.
"""
from __future__ import annotations

import json
import os
import re
import stat
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

#: The tool names a hook payload carries, in Claude Code's spelling (the other host renames its own tools on the wire),
#: and the input field each names its target in.
FIELDS = {"Read": "file_path", "Grep": "path", "Bash": "command"}

SEG = r'[^/\s"\x27`$\\<>|;&(){}\[\],*?=:]+'
#: <agent>/temp/scratch/<c1>[/<c2>]: the directory name before temp/scratch is the agent, whatever the agents parent is
#: called; agent_dir() decides where that agent really lives, and an entry that is not there is skipped. It matches
#: a "/"-spelled copy of the text (used_entries), and a run of separators counts as one.
REF = re.compile(r'(?:(' + SEG + r')/+)?temp/+scratch/+(' + SEG + r')(?:/+(' + SEG + r'))?')
VAR = re.compile(r'\$(?:\{(MIND_SID|MIND_AGENT)\}|(MIND_SID|MIND_AGENT)(?![A-Za-z0-9_]))')
NAME_OK = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]*')
SEP = re.compile(r'\|\||&&|;|\n|\|')
HEREDOC = re.compile(r'<<-?\s*[\x27"]?[A-Za-z_][A-Za-z0-9_]*[\x27"]?')
WRITE_VERBS = {"mkdir", "touch", "rm", "rmdir", "truncate", "shred", "chmod", "chown", "ln", "tee", "mktemp", "split",
               "fallocate", "dd"}
COPY_VERBS = {"cp", "mv", "rsync", "scp", "install"}
LIST_VERBS = {"ls", "stat", "find", "du", "tree", "test", "[", "[[", "realpath", "readlink", "file", "df", "dirname",
              "basename"}
SKIP_VERBS = {"sudo", "env", "time", "nohup", "exec", "command", "builtin", "then", "do", "else", "if", "while", "for",
              "!", "{", "(", "xargs"}
INLINE_CODE = {"python", "python3", "py", "node", "ruby", "perl"}
SHELLS = {"bash", "sh", "zsh", "dash"}      # `bash -c '<cmd>'` is judged by <cmd>, never as code text


def _verb(toks):
    """(the command a token list runs, the tokens after it): env assignments, cd, timeout and wrappers skipped."""
    i = 0
    while i < len(toks):
        base = os.path.basename(toks[i].strip('"\x27'))
        if re.match(r'^[A-Za-z_][A-Za-z0-9_]*=', toks[i]):
            i += 1
        elif base in ("cd", "timeout"):
            i += 2
        elif base in SKIP_VERBS:
            i += 1
        else:
            return base, toks[i + 1:]
    return None, []


def bash_op(cmd, s, e):
    """What the command does with the path at cmd[s:e]: R read or run, W write, L list, C code text."""
    hm = HEREDOC.search(cmd)
    if hm and s > hm.end():
        return "C"
    while s > 0 and cmd[s - 1] not in ' \t\n"\x27`=(<>|;&,':
        s -= 1
    while e < len(cmd) and cmd[e] not in ' \t\n"\x27`=(<>|;&,':      # REF stops at the entry name: the token goes on
        e += 1
    a = 0
    for m in SEP.finditer(cmd, 0, s):
        a = m.end()
    m2 = SEP.search(cmd, s)
    b = m2.start() if m2 else len(cmd)
    if re.search(r'(?:^|[\s0-9&])>>?\s*["\x27]?$', cmd[a:s]) or re.search(r'&>\s*["\x27]?$', cmd[a:s]):
        return "W"
    verb, rest = _verb(cmd[a:b].split())
    while verb in SHELLS:
        k = next((n for n, t in enumerate(rest) if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", t)), None)
        if k is None:
            break
        verb, rest = _verb(rest[k + 1:])
    if verb is None:
        return "R"
    flags = [t for t in rest if t.startswith("-")]
    if verb in INLINE_CODE and any(f in ("-c", "-e") for f in flags):
        return "C"
    if verb == "sed" and any(f.startswith("-i") or f == "--in-place" for f in flags):
        return "W"
    if verb in WRITE_VERBS:
        return "W"
    if verb in COPY_VERBS:
        return "R" if [t for t in cmd[e:b].split() if not t.startswith("-")] else "W"
    if verb in LIST_VERBS:
        return "L"
    return "R"


def _bound_agent(sid):
    """The agent session sid is bound to, "" when none: the resolver the other per-call hooks use."""
    from _paths import PROJECT_ROOT
    from _resolve_agent_from_sid import resolve
    return resolve(sid, Path(PROJECT_ROOT))


def _scratch_home(agent):
    from _paths import agent_dir
    return agent_dir(agent) / "temp" / "scratch"


def stamp(path):
    """Mark path as used now: mtime and atime to now, ctime follows."""
    os.utime(path, None)


def expand(text, sid):
    """text with $MIND_SID and $MIND_AGENT replaced by this session's values. A name with no value stays as
    written, and the path pattern then declines it."""
    if "MIND_" not in text:
        return text
    values = {}
    if NAME_OK.fullmatch(sid):
        values["MIND_SID"] = sid
        if "MIND_AGENT" in text:
            agent = _bound_agent(sid)
            if NAME_OK.fullmatch(agent or ""):
                values["MIND_AGENT"] = agent
    return VAR.sub(lambda m: values.get(m.group(1) or m.group(2), m.group(0)), text)


def entry_of(agent, c1, c2):
    """The top-level entry agent/temp/scratch/c1[/c2] names, when it exists and is no symlink; else None.
    c1 is a <SID> root when it is a directory (the entry is c2 inside it), else a loose file in the home."""
    if not NAME_OK.fullmatch(agent) or c1 in (".", "..") or c2 in (".", ".."):
        return None
    path = _scratch_home(agent) / c1
    try:
        if stat.S_ISDIR(os.lstat(path).st_mode):
            if not c2:
                return None
            path = path / c2
        if stat.S_ISLNK(os.lstat(path).st_mode):
            return None
    except OSError:
        return None
    return path


def used_entries(payload):
    """The existing top-level scratch entries this call reads or runs, in order of appearance, each once."""
    field = FIELDS.get(payload.get("tool_name"))
    tin = payload.get("tool_input")
    text = tin.get(field) if field and isinstance(tin, dict) else None
    if not isinstance(text, str) or "scratch" not in text:
        return []
    text = expand(text, str(payload.get("session_id") or ""))
    # A Windows path is backslashed (guard-1884). Match on a "/"-spelled copy of the same length, so the positions
    # REF reports still point into the command that bash_op classifies.
    slashed = text.replace("\\", "/")
    found = []
    for m in REF.finditer(slashed):
        agent, c1, c2 = m.groups()
        if agent is None:
            continue
        if field == "command" and bash_op(text, m.start(), m.end()) != "R":
            continue                    # a Read or Grep names what it reads; a command is classified
        path = entry_of(agent, c1, c2)
        if path is not None and path not in found:
            found.append(path)
    return found


def main():
    try:
        from hook_helpers import _read_stdin_bounded

        payload = json.loads(_read_stdin_bounded() or "{}")
        if isinstance(payload, dict):
            for path in used_entries(payload):
                try:
                    stamp(path)
                except OSError:
                    pass
    except Exception:  # noqa: BLE001 -- a hook that cannot decide touches nothing and never breaks a turn
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
