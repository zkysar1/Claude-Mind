"""destructive_op_gate -- guard-939 (archive-before-delete) as a PreToolUse[Bash] check.

guard-939: no destructive data operation without a verified independent archive.
Until this module the rule was honor-system. This is the Bash-visible half of its
enforcement, called from bash-store-write-guard.py (already registered on the Bash
matcher, so no hook-definition change). Two detectors, one verdict.

LOCAL -- a recursive `rm` of a governed directory. Governed = an agent directory, a
direct or deeper child of WORLD_PATH or META_PATH, or any ancestor that contains one.
Temp, scratch, caches and per-session scratch are exempt: they are not data the system
cannot regenerate. A target that does not exist, or is empty, loses nothing and passes.
Everything else needs PROOF, named in the same command (or an earlier assignment in it):

    ARCHIVE_COPY=<dir or .tar/.tgz> rm -rf <target>

The gate does NOT trust the token. It re-reads both trees itself and requires, for every
regular file under the target, the same relative path in the archive with the same size
and sha256 (guard-6388: an independent axis, not the predicate that chose the delete set;
guard-6946: scoped by the manifest, not the directory), plus a top-level RECEIPT* file
beside the archive that names the target (archive-before-delete step 6). The archive may
not sit inside the target. A vacuous comparison is a refusal, never a pass (guard-2560).
A copy made by the same command cannot satisfy it -- the archive is read at hook time,
which is the point: archive, verify, THEN delete are separate steps.

REMOTE -- a registry-driven verb list. The domain names its destructive CLI verbs and the
resources they must not touch from a bare command in `config/destructive-op-registry.yaml`
(world overlay, read through _world_config; absent or malformed = inert, the safe-empty
default). A registered hit is refused outright: the canonical executors run the whole
protocol, and they are scripts, so the hook never sees their inner calls.

THE REFUSAL NAMES THE PROOF, NOT AN OVERRIDE. There is no waiver flag, no token that
asserts instead of proves (guard-5502: a refusal that ends with its own exception is read
as a procedure). Passing means doing the archive.

For a WORLD_PATH target the refusal also names core/scripts/world-delete.sh: on an own-cloud
store the plain rm the proof unlocks does not stick (the own-cloud sync restores the files), and
world-delete.sh takes file paths, not directories (g-115-14911).

FAIL OPEN on every internal fault -- a parse or IO error, an unreadable registry, a
timeout -- and say so in the verdict's `notes`; the caller logs them. A broken gate is
recoverable, a fail-closed one stalls every loop. The one exception is deliberate: a
target that IS governed but cannot be verified (a variable the gate cannot resolve, a
tree too large to hash in the hook) is refused, because "I measured nothing" must never
read as "nothing is wrong" (guard-2560).

An unclosed quote does not fail the whole command open: the text before the break is
checked, the command the break fell inside is dropped (it cannot run), and the verdict
carries `partial_parse`.

KNOWN LIMITS (stated so a green run is not read as total coverage): a delete typed inside
an interpreter program (shutil.rmtree, a cloud SDK call), find -delete, git clean,
xargs rm, a script that deletes internally, a program fed to a shell by here-string or
pipe (only a heredoc body is read as code), a variable the gate cannot resolve at the
START of a path, a `cd` through a variable, the race between this check and the delete
itself, and the device verbs it does not read: dd of=, tee and a device path built inside a
script (the device detector reads cp, ln, mv, install, rm, truncate and redirects only). The archive's own durability (no retention clock, outside the sync root) is a
human judgment this gate cannot see.

deny text is built by CONCATENATION, never str.format (guard-3803).

Reference: core/config/conventions/destructive-op-gate.md (behavior, registry schema,
`--check-registry`). Rationale (WHY substitutions are lifted before lexing, why an
unclosed quote keeps its prefix): core/config/rationale/destructive-op-gate.md
"""
from __future__ import annotations

import hashlib
import os
import re
import shlex
import stat
import time
from pathlib import Path

PROOF_VAR = "ARCHIVE_COPY"
# The refusal text for a WORLD_PATH target (). On an own-cloud store the plain rm that
# the proof unlocks does not stick, so the refusal names the tool that does (world_delete.py).
WORLD_DELETE_NOTE = (
    " WORLD_PATH on an own-cloud (synced) store: a plain rm does not stick, because the store copy survives it"
    " and the own-cloud sync restores the files. Delete world files with: bash core/scripts/world-delete.sh"
    " <world-rel-path>... --reason \"<why>\" [--goal <id>] (a dry run until you add --apply; --apply archives"
    " offsite and verifies the copy, records the deletion in world/deletions.jsonl, deletes both lanes and reads"
    " back). It takes file paths, not directories (a directory argument is skipped as absent): pass each file"
    " under the target. Detail: core/scripts/world_delete.py."
)
MAX_FILES = 50000
MAX_HASH_BYTES = 512 * 1024 * 1024
MAX_SECONDS = 20.0
MAX_DEPTH = 4
MAX_BRACE = 64
UNRES = "\x00"  # sentinel for a piece of a path the gate cannot resolve

EXEMPT_COMPONENTS = frozenset({
    "temp", "tmp", "scratch", "__pycache__", ".pytest_cache", "node_modules", ".cache",
})
SHELLS = frozenset({"bash", "sh", "zsh", "dash", "ksh"})
SHELL_VALUE_OPTS = frozenset({"-o", "+o", "-O", "+O", "--rcfile", "--init-file"})
KEYWORDS = frozenset({"do", "then", "else", "elif", "if", "while", "until", "!", "{", "}", "done", "fi", "esac"})
# Device-path refusal (): refuse a command that destroys, moves, overwrites or
# creates by redirect a path under /dev, /proc or /sys.  Verbs that remove, move, truncate or
# install refuse ANY device path, sinks included; redirects, cp and ln that do not force let the
# sinks through; everything under /dev/shm (judged on the normalised path) is left alone.
# : the wrapper's fifth needle (bash-store-write-guard.sh) keeps these reachable.
DEVICE_ROOTS = frozenset({"dev", "proc", "sys"})
DEVICE_SINK_NAMES = frozenset({"null", "stdout", "stderr", "tty"})
# Two kernel switches that hold no data: a write gives page cache back, nothing is lost ( measured it
# on a laptop whose Linux guest shares memory with a desktop program). Exact spelling only, redirects only.
DEVICE_SWITCHES = frozenset({"/proc/sys/vm/drop_caches", "/proc/sys/vm/compact_memory"})
# wrapper -> options that consume a following value
WRAPPER_VALUE_OPTS = {
    "sudo": {"-u", "-g", "-h", "-p", "-C", "-D", "-R", "-T", "-r", "-t"},
    "nice": {"-n"},
    "ionice": {"-c", "-n", "-p"},
    "env": {"-u", "-C", "-S"},
    "timeout": {"-s", "-k"},
    "stdbuf": set(),
    "command": set(),
    "builtin": set(),
    "nohup": set(),
    "time": set(),
    "exec": {"-a"},
    "setsid": set(),
}
_ASSIGN_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", re.S)
_HEREDOC_RE = re.compile(r"<<(-?)\s*(?:\"([^\"]+)\"|'([^']+)'|([A-Za-z_][A-Za-z0-9_]*))")
_VAR_RE = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)(?::?-([^}]*))?\}|([A-Za-z_][A-Za-z0-9_]*))")
_LEFTOVER_RE = re.compile(r"\$\{[^}]*\}|\$\(\([^)]*\)\)|\$[^/\s\"']*")
_PUNCT = set(";&|()<>")


class _TooLarge(Exception):
    pass


class Finding:
    """One refused operation: where, why, and what the caller should do instead."""

    def __init__(self, kind, target, why, instead):
        self.kind = kind
        self.target = target
        self.why = why
        self.instead = instead

    def as_list(self):
        return [self.kind, self.target, self.why]


class Verdict:
    def __init__(self, findings=None, notes=None):
        self.findings = list(findings or [])
        self.notes = list(notes or [])

    @property
    def refuse(self):
        return bool(self.findings)

    def log_hits(self):
        return [f.as_list() for f in self.findings]

    def text(self):
        if not self.findings:
            return ""
        parts = [
            "destructive operation refused (guard-939, archive-before-delete). "
            "Nothing in this command ran: a refused Bash call is refused whole, so "
            "re-check any earlier step of it before relying on it.\n"
        ]
        for f in self.findings[:4]:
            parts.append("\n- " + f.kind + ": `" + f.target + "`\n  " + f.why + "\n  " + f.instead)
        if len(self.findings) > 4:
            parts.append("\n- ... and " + str(len(self.findings) - 4) + " more")
        parts.append(
            "\n\nThe rule is in .claude/rules/archive-before-delete.md: enumerate, read the "
            "recovery layers, copy to a place the live system does not read and no retention "
            "clock touches, verify the copy, write a RECEIPT beside it, and only then delete. "
            "Authorization to delete does not waive the archive. If the archive step cannot be "
            "done, the delete does not happen; file the reason with aspirations-add-goal.sh and "
            "continue with the goal."
        )
        return "".join(parts)


class Ctx:
    """Everything the gate needs from its surroundings; built once per hook call.

    `is_windows` is a test seam, default the host. The Windows spellings only occur on a
    Windows host while dev and staging are POSIX, so without the seam a green suite would be
    evidence about the POSIX branch alone (guard-1999)."""

    def __init__(self, project_root, agents_root, world_path, meta_path, cwd, env, registry=None, is_windows=None):
        self.project_root = project_root
        self.win = os.name == "nt" if is_windows is None else bool(is_windows)
        self.cwd = cwd or project_root
        self.env = dict(env or {})
        self.registry = registry or {}
        self.roots = []  # (label, [segments])
        led = []
        for label, p in (("an agent directory", agents_root), ("WORLD_PATH", world_path), ("META_PATH", meta_path)):
            if p:
                self.roots.append((label, _split_abs(p, self.win)))
                if not self.win and _real(p) != p:  # configured through a link: also where it leads
                    led.append((label, _split_abs(_real(p))))
        self.roots += led  # after every typed root, so what matched before still matches first


def _real(path):
    """os.path.realpath, or `path` itself when the host cannot follow it: one name the gate cannot resolve must not
    stop it judging the others, since an exception here empties the whole verdict."""
    try:
        return os.path.realpath(path)
    except (OSError, ValueError, RecursionError):
        return path


def _split_abs(p, win=False):
    if win:
        return _abs_segments(p, "", True)
    return [s for s in os.path.normpath(p).replace("\\", "/").split("/") if s]


def build_context(project_root, agent="", cwd="", env=None, registry=None, world_path=None, meta_path=None):
    """Resolve the governed roots the same way the path hooks do. Never raises."""
    env = dict(env if env is not None else os.environ)
    try:
        project_root = os.path.abspath(project_root or env.get("PROJECT_ROOT") or ".")
        try:
            from _paths import AGENTS_PARENT_DIR
        except Exception:
            AGENTS_PARENT_DIR = "agents"
        agents_root = os.path.join(project_root, AGENTS_PARENT_DIR) if AGENTS_PARENT_DIR else project_root
        if world_path is None or meta_path is None:
            conf = {}
            if agent:
                try:
                    from _path_roots import read_paths_conf
                    conf = read_paths_conf(os.path.join(agents_root, agent, "local-paths.conf")) or {}
                except Exception:
                    conf = {}
            world_path = world_path if world_path is not None else conf.get("WORLD_PATH")
            meta_path = meta_path if meta_path is not None else conf.get("META_PATH")
        for k, v in (("PROJECT_ROOT", project_root), ("WORLD_PATH", world_path), ("META_PATH", meta_path),
                     ("MIND_AGENT", agent)):
            if v:
                env.setdefault(k, v)
        if registry is None:
            registry = load_registry()
        return Ctx(project_root, agents_root, world_path, meta_path, cwd or project_root, env, registry)
    except Exception:
        return Ctx("", "", None, None, cwd or "", env, registry or {})


def load_registry():
    """The world overlay, or {} (inert) when absent, empty or malformed."""
    try:
        from _world_config import load_world_config
        cfg = load_world_config("destructive-op-registry", default={})
        return cfg if isinstance(cfg, dict) else {}
    except Exception:
        return {}


# ---------------------------------------------------------------- parsing ----

def _prescan(text):
    """Normalise a command: unquoted newlines become `;`, comments and line continuations
    go, every `$( )` / backtick substitution is lifted out (UNRES left in its place), and
    heredoc bodies are lifted out. Returns (normalised, bodies); each body is walked as a
    script -- a substitution always is, a heredoc only when its owner runs stdin as one.
    Substitutions are lifted HERE, with the quote state in hand: once a flat lexer has
    unquoted the words, a `$(... awk '{print $5}')` inside double quotes no longer splits
    at its own boundaries."""
    out = []
    bodies = []
    pending = []  # (tag, strip_tabs, owner_runs_stdin_as_script)
    i, n = 0, len(text)
    sq = dq = False

    def lift(at):
        """If a substitution opens at `at`: queue its body, leave UNRES, return the index
        after it. -1 when none opens there or it never closes (the lexer reports that)."""
        if text[at] == "`":
            start, end = at + 1, text.find("`", at + 1)
        elif text.startswith("$(", at) and not text.startswith("$((", at):
            start, end = at + 2, _sub_end(text, at + 2)
        else:
            return -1
        if end == -1:
            return -1
        bodies.append(text[start:end])
        out.append(UNRES)
        return end + 1

    while i < n:
        c = text[i]
        if sq:
            out.append(c)
            if c == "'":
                sq = False
            i += 1
            continue
        if c in "$`":
            k = lift(i)
            if k != -1:
                i = k
                continue
        if dq:
            if c == "\\" and i + 1 < n:
                out.append(c + text[i + 1])
                i += 2
                continue
            out.append(c)
            if c == '"':
                dq = False
            i += 1
            continue
        if c == "\\":
            if i + 1 < n and text[i + 1] == "\n":
                i += 2
                continue
            out.append(c + (text[i + 1] if i + 1 < n else ""))
            i += 2
            continue
        if c == "'":
            sq = True
            out.append(c)
            i += 1
            continue
        if c == '"':
            dq = True
            out.append(c)
            i += 1
            continue
        if c == "#" and (i == 0 or text[i - 1] in " \t\n;&|("):
            j = text.find("\n", i)
            i = n if j == -1 else j
            continue
        if c == "<" and text.startswith("<<<", i):
            out.append("<<<")  # a here-string: its word is an operand; re-reading the 2nd `<` would open a heredoc
            i += 3
            continue
        if c == "<" and text.startswith("<<", i):
            m = _HEREDOC_RE.match(text, i)
            if m:
                tag = m.group(2) or m.group(3) or m.group(4)
                owner = re.split(r"[;&|(]", "".join(out))[-1].split()
                pending.append((tag, m.group(1) == "-", _stdin_is_script(owner)))
                out.append(m.group(0))
                i = m.end()
                continue
        if c == "\n":
            out.append(";")
            i += 1
            for tag, strip, is_shell in pending:
                body, i = _take_heredoc(text, i, tag, strip)
                if is_shell:
                    bodies.append(body)
            pending = []
            continue
        out.append(c)
        i += 1
    return "".join(out), bodies


def _take_heredoc(text, i, tag, strip_tabs):
    lines = []
    n = len(text)
    while i <= n:
        j = text.find("\n", i)
        line = text[i:] if j == -1 else text[i:j]
        cmp = line.lstrip("\t") if strip_tabs else line
        i = n + 1 if j == -1 else j + 1
        if cmp == tag:
            break
        lines.append(line)
        if j == -1:
            break
    return "\n".join(lines), min(i, n)


def _sub_end(text, i):
    """Index of the `)` closing a `$(` whose body starts at `i`, or -1. Quotes, escapes and
    nested substitutions are honoured, so a quote inside the body never reads as the
    enclosing string closing."""
    n, depth = len(text), 1
    sq = dq = False
    pending = []  # heredocs opened on the current line: their bodies are prose, not shell
    while i < n:
        c = text[i]
        if sq:
            sq = c != "'"
        elif c == "\\":
            i += 1
        elif c == "$" and text.startswith("(", i + 1) and not text.startswith("((", i + 1):
            i = _sub_end(text, i + 2)
            if i == -1:
                return -1
        elif c == "`":
            i = text.find("`", i + 1)
            if i == -1:
                return -1
        elif dq:
            dq = c != '"'
        elif c == "<" and text.startswith("<<<", i):
            i += 2  # a here-string: skip all three, or its 2nd `<` reads as a heredoc opener
        elif c == "<" and text.startswith("<<", i) and _HEREDOC_RE.match(text, i):
            m = _HEREDOC_RE.match(text, i)
            pending.append((m.group(2) or m.group(3) or m.group(4), m.group(1) == "-"))
            i = m.end() - 1
        elif c == "\n" and pending:
            for tag, strip in pending:
                i = _take_heredoc(text, i + 1, tag, strip)[1]
            pending = []
            continue
        elif c == "'":
            sq = True
        elif c == '"':
            dq = True
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _unwrap(words, prefix=None):
    """Strip leading wrapper commands (sudo, env, timeout, ...) and their options. With
    `prefix`, the `NAME=value` assignments an `env` wrapper carries are recorded into it."""
    while words:
        base = os.path.basename(words[0])
        if base not in WRAPPER_VALUE_OPTS:
            break
        vopts = WRAPPER_VALUE_OPTS[base]
        j = 1
        while j < len(words) and words[j].startswith("-") and words[j] != "--":
            j += 2 if words[j] in vopts else 1
        if j < len(words) and words[j] == "--":
            j += 1
        if base == "timeout" and j < len(words):
            j += 1
        if base == "env":
            while j < len(words) and _ASSIGN_RE.match(words[j]):
                if prefix is not None:
                    m = _ASSIGN_RE.match(words[j])
                    prefix[m.group(1)] = _expand(m.group(2), prefix)[0]
                j += 1
        words = words[j:]
    return words


def _stdin_is_script(owner):
    """True when a heredoc fed to this command is RUN: a shell given no script file, or told
    to read its program from stdin (-s, -). `bash tool.sh <<EOF` hands tool.sh data, and so
    does `bash -c STR <<EOF`; neither body is code."""
    while owner and _ASSIGN_RE.match(owner[0]):
        owner = owner[1:]
    owner = _unwrap(owner)
    if not owner or os.path.basename(owner[0]) not in SHELLS:
        return False
    args, j = [], 1
    while j < len(owner):
        w = owner[j]
        j += 1
        if re.fullmatch(r"\d*[<>]+&?-?\d*", w):  # a bare redirect operator owns the next word
            j += 1
        elif re.match(r"\d*[<>]", w):  # operator with its target attached
            continue
        elif w in SHELL_VALUE_OPTS:
            j += 1
        else:
            args.append(w)
    return "-" in args or any(re.fullmatch(r"-[A-Za-z]*s[A-Za-z]*", a) for a in args) \
        or not any(not a.startswith("-") for a in args)


def _tokens(norm):
    """(tokens, complete). A lexing failure -- an unclosed quote -- keeps what was read
    before it rather than discarding the whole command: the text ahead of the break is
    still a command someone typed."""
    lex = shlex.shlex(norm, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    lex.commenters = ""
    toks = []
    while True:
        try:
            tok = lex.get_token()
        except ValueError:
            return toks, False
        if tok is None:
            return toks, True
        toks.append(tok)


def _segments(norm):
    """(segments, redirect_targets_per_segment, complete): the simple-command word lists of
    normalised text, paired with the raw words each segment's redirects write to.
    Redirect operators, the word after them and a file-descriptor digit before them are
    dropped from the word list; the targets written to are collected per-segment for the
    device detector. An incomplete lex drops the command it broke in the middle of."""
    toks, complete = _tokens(norm)
    segs, cur = [], []
    seg_targets, cur_targets = [], []
    skip = writes = dup = False
    for tok in toks:
        if tok and set(tok) <= _PUNCT:
            if any(ch in tok for ch in "<>"):
                if cur and cur[-1].isdigit():
                    cur.pop()
                skip = True
                writes = ">" in tok  # `<`, `<<` and `<<<` only read
                dup = tok[-1] == "&" and tok[0] in "<>"  # `2>&1`: the word after it is a descriptor, not a path
                continue
            skip = False
            if cur:
                segs.append(cur)
                seg_targets.append(cur_targets)
            cur = []
            cur_targets = []
            continue
        if skip:
            skip = False
            if writes and not (dup and (tok.isdigit() or tok == "-")):  # tok is the redirect's target
                cur_targets.append(tok)
            continue
        cur.append(tok)
    if cur and complete:
        segs.append(cur)
        seg_targets.append(cur_targets)
    return segs, seg_targets, complete


def _brace(s):
    """Minimal brace expansion: {a,b,c} with nesting, capped. {a..b} is left alone."""
    m = re.search(r"\{([^{}]*,[^{}]*)\}", s)
    if not m:
        return [s]
    out = []
    for alt in m.group(1).split(","):
        out.extend(_brace(s[:m.start()] + alt + s[m.end():]))
        if len(out) > MAX_BRACE:
            break
    return out[:MAX_BRACE]


def _expand(word, env):
    """Expand one word to a list of strings; unresolvable pieces become UNRES."""
    res = []
    for s in _brace(word):
        if s == "~" or s.startswith("~/"):
            s = (env.get("HOME") or UNRES) + s[1:]

        def rep(m):
            name = m.group(1) or m.group(3)
            val = env.get(name)
            if val:
                return val
            if m.group(1) is not None and m.group(2) is not None:
                return m.group(2)
            return UNRES

        s = _VAR_RE.sub(rep, s)
        s = _LEFTOVER_RE.sub(UNRES, s)
        res.append(s)
    return res


class _Cmd:
    def __init__(self, words, env, cwd, remote_only, created, redirect_targets=None):
        self.words = words
        self.env = env
        self.cwd = cwd
        self.remote_only = remote_only
        self.created = created
        self.redirect_targets = redirect_targets or []


def _walk(text, env, cwd, depth, remote_only, out, created, ctx, notes):
    """Append every simple command in `text` to `out`, in order, tracking assignments."""
    if depth > MAX_DEPTH:
        return
    norm, bodies = _prescan(text)
    segs, seg_targets, complete = _segments(norm)
    if not complete:
        notes.append("partial_parse")
    for si, seg in enumerate(segs):
        words = list(seg)
        while words and words[0] in KEYWORDS:
            words = words[1:]
        if not words:
            continue
        if words[0] in ("for", "case", "select", "function"):
            continue
        prefix = dict(env)
        if os.path.basename(words[0]) == "export":
            words = words[1:]
        rest = []
        for w in words:
            m = _ASSIGN_RE.match(w)
            if m and not rest:
                v = _expand(m.group(2), prefix)[0]
                prefix[m.group(1)] = v
                continue
            rest.append(w)
        if not rest:
            env.update({k: v for k, v in prefix.items() if k not in env or env[k] != v})
            continue
        words = _unwrap(rest, prefix)
        if not words:
            continue
        base = os.path.basename(words[0])
        if base == "cd" and len(words) > 1:
            tgt = _expand(words[1], prefix)[0]
            if UNRES not in tgt:
                if ctx.win:
                    cwd = _seg_path(_abs_segments(tgt, cwd, True), True)
                else:
                    cwd = os.path.normpath(tgt if tgt.startswith("/") else os.path.join(cwd, tgt))
            continue
        if base == "mkdir":
            for w in words[1:]:
                if not w.startswith("-"):
                    for e in _expand(w, prefix):
                        made = _abs_segments(e, cwd, ctx.win)
                        # and where it leads, for a delete that reaches it through a link
                        led = made if ctx.win or (made and made[0] is None) else _led_to(e, cwd)
                        created.append((made, led))
        if base in SHELLS:
            script = _shell_script(words)
            if script is not None:
                _walk(script, dict(prefix), cwd, depth + 1, remote_only, out, created, ctx, notes)
                continue
        if base == "eval" and len(words) > 1:
            _walk(" ".join(words[1:]), dict(prefix), cwd, depth + 1, remote_only, out, created, ctx, notes)
            continue
        out.append(_Cmd(words, prefix, cwd, remote_only, created,
                        redirect_targets=seg_targets[si] if si < len(seg_targets) else []))
        # remote-exec wrappers: the quoted command runs elsewhere -- remote detector only
        rew = set((ctx.registry or {}).get("remote_exec_wrappers") or [])
        names = {os.path.basename(w) for w in words[:2]}
        if rew & names or base == "ssh":
            for w in words[1:]:
                if " " in w:
                    _walk(w, dict(prefix), cwd, depth + 1, True, out, created, ctx, notes)
    for body in bodies:
        _walk(body, dict(env), cwd, depth + 1, remote_only, out, created, ctx, notes)


def _shell_script(words):
    """The string a `bash -c STR` runs, or None when it is not a -c invocation."""
    i = 1
    while i < len(words):
        w = words[i]
        if w in ("-o", "+o", "-O", "+O"):  # takes a value word: `bash -o pipefail -c STR`
            i += 2
            continue
        if w.startswith(("-", "+")) and not w.startswith("--") and "c" in w[1:]:
            return words[i + 1] if i + 1 < len(words) else None
        if not w.startswith(("-", "+")):
            return None
        i += 1
    return None


# ------------------------------------------------------- classification ----

_DRIVE_RE = re.compile(r"^[a-z]:(?:/|$)")


def _win_canon(p):
    """A Windows-host path in the one spelling the gate compares: forward slashes, Git Bash's
    drive form `/c/x` as `c:/x`, a lower-case drive letter, no repeated or trailing separator.
    `_path_roots.norm_path` is the shared normalizer; it leaves a bare `/c` (the drive root) alone."""
    from _path_roots import norm_path
    out = norm_path(p)
    if len(out) == 2 and out[0] == "/" and out[1].isalpha():
        out = out[1].lower() + ":"
    return out


def _abs_segments(value, cwd, win=False):
    if value.startswith(UNRES):
        # A variable at the START of a path is almost always an absolute prefix (or empty,
        # which makes it absolute too): the base is unknown, so do not anchor it to cwd.
        return [None] + [None if UNRES in p else p for p in value.split("/")[1:] if p not in ("", ".")]
    if win:
        # Backslashes, `C:/x` and Git Bash's `/c/x` name one place, and a drive-letter path is
        # absolute: read as relative it was joined onto cwd, so no target could reach a governed
        # root and the gate refused nothing. Windows paths are case-insensitive, so every segment
        # is folded: a payload cwd typed in another case must still meet the configured roots.
        value, cwd = _win_canon(value), _win_canon(cwd)
        absolute = value.startswith("/") or _DRIVE_RE.match(value) is not None
    else:
        absolute = value.startswith("/")
    if not absolute:
        value = cwd.rstrip("/") + "/" + value
    segs = []
    for part in value.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if segs:
                segs.pop()
            continue
        segs.append(None if UNRES in part else part.lower() if win else part)
    return segs


def _match(a, b):
    """Segment equality where an unresolved segment (None) matches anything."""
    return a is None or b is None or a == b


def _prefix_match(segs, root):
    return len(segs) >= len(root) and all(_match(s, r) for s, r in zip(segs, root))


def _classify(segs, ctx):
    """None when the target is not governed data; else a label naming the root it hits.
    The filesystem root (no segments) contains every governed root, so it is governed."""
    if segs and segs[0] is None:
        return None
    for label, root in ctx.roots:
        if len(segs) <= len(root):
            if all(_match(s, r) for s, r in zip(segs, root)):
                return "contains " + label
            continue
        if not _prefix_match(segs, root):
            continue
        rel = segs[len(root):]
        if any(r in EXEMPT_COMPONENTS for r in rel if r is not None):
            return None
        if label == "an agent directory" and len(rel) >= 4 and rel[1] == "sessions":
            return None  # <agent>/sessions/<SID>/<anything>: per-session scratch
        return label
    return None


def _seg_path(segs, win=False):
    if win and segs and _DRIVE_RE.match(segs[0]):
        return segs[0] + "/" + "/".join(segs[1:])  # `c:/x`: a leading slash would make it `/c:/x`, which names nothing
    return "/" + "/".join(segs)


def _led_to(value, cwd, upto=None):
    """Segments of the directory `value` leads to, with every link on the way followed, as rm follows them. A last name
    without a slash behind it stays as typed: if that is a link, rm removes the link alone. So does a name the gate
    cannot read, with everything after it; what stands in front of it is followed, since an empty variable there
    leaves that directory as the target. `upto` follows only the links among the first `upto` names."""
    parts = os.path.join(cwd, value).split("/")
    cut = next((i for i, p in enumerate(parts) if UNRES in p), len(parts) - 1)
    if upto is not None:
        cut = min(cut, upto)
    return _abs_segments("/".join([_real("/".join(parts[:cut]) or "/")] + parts[cut:]), "")


def _native_path(value, cwd, win):
    """`value` as a path the host can open, joined onto `cwd` when it is relative."""
    if win:
        return _seg_path(_abs_segments(value, cwd, True), True)
    return value if value.startswith("/") else os.path.join(cwd, value)


# ---------------------------------------------------------- the proof ----

def _sha(path, budget):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            b = fh.read(1 << 20)
            if not b:
                break
            budget["bytes"] -= len(b)
            if budget["bytes"] < 0 or time.monotonic() > budget["deadline"]:
                raise _TooLarge()
            h.update(b)
    return h.hexdigest()


def _target_files(root):
    files = []
    for dp, dn, fn in os.walk(root, followlinks=False):
        for f in fn:
            ap = os.path.join(dp, f)
            try:
                st = os.lstat(ap)
            except OSError:
                continue
            if not (stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode)):
                continue
            files.append((os.path.relpath(ap, root).replace(os.sep, "/"), ap, st))
            if len(files) > MAX_FILES:
                raise _TooLarge()
    return files


def _receipt_ok(archive_dir, target):
    try:
        for name in os.listdir(archive_dir):
            if re.match(r"(?i)^receipt(\..*)?$", name):
                p = os.path.join(archive_dir, name)
                if os.path.isfile(p) and os.path.getsize(p) >= 40:
                    text = Path(p).read_text(encoding="utf-8", errors="replace")
                    if target in text or os.path.basename(target) in text:
                        return True
    except OSError:
        pass
    return False


def _is_tar(path):
    if not os.path.isfile(path):
        return False
    import tarfile
    return tarfile.is_tarfile(path)


def _tar_key(name):
    """A tar member name as a relative path: leading `./` and `/` go, a leading dot of a
    hidden entry stays (`lstrip("./")` would eat it)."""
    while name.startswith("./"):
        name = name[2:]
    return name.lstrip("/")


def verify_archive(target, archive, budget=None):
    """(ok, reason). Every regular file under `target` must exist in `archive` at the same
    relative path (directly or under the target's basename) with the same size and sha256."""
    budget = budget or {"bytes": MAX_HASH_BYTES, "deadline": time.monotonic() + MAX_SECONDS}
    target = os.path.realpath(target)
    if not os.path.exists(archive):
        return False, "the archive named does not exist at hook time"
    arch = os.path.realpath(archive)
    if arch == target or arch.startswith(target + os.sep) or target.startswith(arch + os.sep):
        return False, "the archive is inside the target (or the target inside the archive): it would die with the delete"
    base = os.path.basename(target)
    try:
        files = _target_files(target)
        if not files:
            return True, "the target holds no files"
        bad = []
        if os.path.isdir(arch):
            if not _receipt_ok(arch, target):
                return False, "no top-level RECEIPT* file in the archive names the target (step 6: restore instructions live WITH the archive)"
            for rel, ap, st in files:
                found = False
                for cand in (os.path.join(arch, rel), os.path.join(arch, base, rel)):
                    if os.path.lexists(cand):
                        if stat.S_ISLNK(st.st_mode):
                            found = os.path.islink(cand) and os.readlink(cand) == os.readlink(ap)
                        else:
                            found = (os.path.getsize(cand) == st.st_size and _sha(cand, budget) == _sha(ap, budget))
                        if found:
                            break
                if not found:
                    bad.append(rel)
        elif _is_tar(arch):
            import tarfile
            if not _receipt_ok(os.path.dirname(arch), target):
                return False, "no RECEIPT* file beside the tarball names the target (step 6)"
            members = {}
            with tarfile.open(arch, "r:*") as tf:
                for m in tf:
                    if m.isreg():
                        members[_tar_key(m.name)] = m
                for rel, ap, st in files:
                    m = members.get(rel) or members.get(base + "/" + rel)
                    ok = False
                    if m is not None and m.size == st.st_size and stat.S_ISREG(st.st_mode):
                        h = hashlib.sha256()
                        fh = tf.extractfile(m)
                        for chunk in iter(lambda: fh.read(1 << 20), b""):
                            budget["bytes"] -= len(chunk)
                            if budget["bytes"] < 0 or time.monotonic() > budget["deadline"]:
                                raise _TooLarge()
                            h.update(chunk)
                        ok = h.hexdigest() == _sha(ap, budget)
                    if not ok:
                        bad.append(rel)
        else:
            return False, "the archive is neither a directory nor a tar archive"
        if bad:
            return False, (str(len(bad)) + " of " + str(len(files)) + " files under the target are missing from the archive "
                           "or differ in size or sha256, e.g. " + ", ".join(bad[:3]))
        return True, "verified " + str(len(files)) + " files"
    except _TooLarge:
        return False, "the tree is too large to hash inside the hook (over " + str(MAX_FILES) + " files, " + str(MAX_HASH_BYTES // (1024 * 1024)) + " MiB or " + str(int(MAX_SECONDS)) + " s): split the delete or use the canonical executor"
    except Exception as exc:
        return False, "the comparison itself failed (" + type(exc).__name__ + "); nothing was measured, so nothing is proven"


# ------------------------------------------------------------- detectors ----

def _rm_targets(words):
    """Operands of a recursive `rm`, or None when this `rm` is not recursive."""
    recursive = False
    ops = []
    end = False
    for w in words[1:]:
        if not end and w == "--":
            end = True
            continue
        if not end and w.startswith("-") and len(w) > 1:
            if w == "--recursive" or (not w.startswith("--") and ("r" in w[1:] or "R" in w[1:])):
                recursive = True
            continue
        ops.append(w)
    return ops if recursive else None


def _is_data_dir(path, raw):
    """True when `path` is a real, non-empty directory: the only kind a delete can lose data
    from. A symlink named without a trailing slash is removed as the link alone. The corpus
    replay overrides this seam to ask 'would it refuse IF the target existed'."""
    if os.path.islink(path) and not raw.endswith("/"):
        return False
    if not os.path.isdir(path):
        return False
    try:
        return bool(os.listdir(path))
    except OSError:
        return True


def _local_findings(cmd, ctx, created, notes):
    words = cmd.words
    if os.path.basename(words[0]) != "rm":
        return []
    ops = _rm_targets(words)
    if not ops:
        return []
    proof = cmd.env.get(PROOF_VAR)
    proof_val = _expand(proof, cmd.env)[0] if proof else None
    if proof_val is not None and UNRES in proof_val:
        proof_val = None
    found = []
    for raw in ops:
        for val in _expand(raw, cmd.env):
            paths = [val]
            if UNRES not in val and any(ch in val for ch in "*?["):
                full = _native_path(val, cmd.cwd, ctx.win)
                import glob
                paths = sorted(glob.glob(full))[:200]
                if not paths:
                    continue
            for p in paths:
                segs = _abs_segments(p, cmd.cwd, ctx.win)
                label = _classify(segs, ctx)
                followed = label is None and not ctx.win and not (segs and segs[0] is None)  # a leading variable has no base
                if followed:
                    parts = os.path.join(cmd.cwd, p).split("/")
                    segs = _led_to(p, cmd.cwd)
                    label = _classify(segs, ctx)
                    # a link further down may lead out of the governed tree: also follow only the links in front of it
                    for upto in range(len(parts) - 2, 1, -1):
                        if label is not None or ".." in parts[upto:]:
                            break
                        segs = _led_to(p, cmd.cwd, upto)
                        label = _classify(segs, ctx)
                if label is None:
                    if segs and segs[0] is None:
                        notes.append("unresolved_target:" + raw[:80])
                    continue
                if any(s is None for s in segs) and any(
                        all(_match(a, b) for a, b in zip(led if followed else made, segs)) for made, led in created):
                    continue  # a wildcard path this command mkdir'd itself: nothing existed to lose
                if any(s is None for s in segs):
                    found.append(Finding(
                        "recursive delete", raw,
                        "the target is a variable the gate cannot resolve, and the part it can read puts it inside governed data (" + label + "). An empty variable here would delete the whole parent.",
                        "Name the directory literally in the command so it can be checked against its archive."))
                    continue
                path = _seg_path(segs, ctx.win)
                if not _is_data_dir(path, p):
                    continue
                world_note = WORLD_DELETE_NOTE if label == "WORLD_PATH" else ""
                if proof_val:
                    ok, why = verify_archive(path, _native_path(proof_val, cmd.cwd, ctx.win))
                    if ok:
                        notes.append("verified:" + path + ":" + why)
                        continue
                    found.append(Finding(
                        "recursive delete", path,
                        "governed data (" + label + "); the archive named in " + PROOF_VAR + " does not prove it: " + why + ".",
                        "Fix the archive (copy what is missing, keep the RECEIPT beside it) and re-issue the delete in a LATER command." + world_note))
                    continue
                found.append(Finding(
                    "recursive delete", path,
                    "governed data (" + label + ") with no verified archive. This is the destruction guard-939 exists to stop; versioning and a backup elsewhere are not an archive until the copy is verified.",
                    "Copy it to a directory outside the target (cp -a), write a top-level RECEIPT.md there that names the target and how to restore, run that in its own command, then issue: " + PROOF_VAR + "=<archive dir> rm -rf <target>. The hook compares every file's path, size and sha256 before it lets the delete run." + world_note))
    return found


# -------------------------------------------------- device-path detectors ----

def _is_device_path(segs):
    """True when the path is under /dev, /proc or /sys."""
    if not segs or segs[0] is None:
        return False
    return segs[0] in DEVICE_ROOTS


def _in_shm(segs):
    """True for a file or directory UNDER /dev/shm (normalised segments); /dev/shm itself is not."""
    return len(segs) >= 3 and segs[0] == "dev" and segs[1] == "shm"


def _is_device_sink_segs(segs):
    """True when the NORMALISED path (dots and '..' already resolved, relative paths already anchored
    to the cwd) is a standard sink (/dev/null, /dev/stdout, /dev/stderr, /dev/tty, /dev/fd/N,
    /dev/tcp/..., /dev/udp/...), is under /dev/shm, or is one of DEVICE_SWITCHES."""
    if not segs:
        return False
    if "/" + "/".join(s or "" for s in segs) in DEVICE_SWITCHES:
        return True
    if segs[0] != "dev" or len(segs) < 2:
        return False
    if _in_shm(segs) or (segs[1] in ("fd", "tcp", "udp") and len(segs) >= 3):
        return True
    return segs[1] in DEVICE_SINK_NAMES and len(segs) == 2


def _is_device_sink(path_str):
    return _is_device_sink_segs(_abs_segments(path_str, "/"))


_COPY_VALUE_OPTS = frozenset({"-t", "--target-directory", "-S", "--suffix"})
_TRUNCATE_VALUE_OPTS = frozenset({"-s", "--size", "-r", "--reference", "-o", "--io-blocks"})


def _is_long_opt(arg, name, least):
    """True when arg is the long option name, whole or shortened: GNU takes any part from least on, which names only one."""
    head = arg.split("=", 1)[0]
    return head.startswith(least) and name.startswith(head)


def _forces(args):
    """True when a cp, ln or mv option list replaces an existing destination: force, remove-destination or a backup."""
    for a in args:
        if a == "--":
            break
        if (_is_long_opt(a, "--force", "--f") or _is_long_opt(a, "--remove-destination", "--rem")
                or _is_long_opt(a, "--backup", "--b")):
            return True
        if len(a) > 1 and a[0] == "-" and a[1] != "-" and any(ch in "fFb" for ch in a[1:]):
            return True
    return False


def _target_dir(args):
    """The directory a -t or --target-directory option names, or None."""
    for i, a in enumerate(args):
        if a == "--":
            break
        if a == "-t" or _is_long_opt(a, "--target-directory", "--t"):
            if "=" in a:
                return a.split("=", 1)[1]
            return args[i + 1] if i + 1 < len(args) else None
    return None


def _device_targets(words):
    """[(verb, raw_path, strict)] for a command word list, or None when not a device verb.
    Raw (unexpanded) paths; the caller expands with cmd.env. strict means ANY device path is
    refused (shm aside); otherwise a standard sink is let through (cp and ln that do not force)."""
    if not words:
        return None
    base = os.path.basename(words[0])
    args = words[1:]
    if base in ("rm", "rmdir", "unlink", "shred"):
        return [("remove", a, True) for a in _positionals(args, set())]
    if base == "truncate":
        return [("truncate", a, True) for a in _positionals(args, _TRUNCATE_VALUE_OPTS)]
    pos = _positionals(args, _COPY_VALUE_OPTS)
    tdir = _target_dir(args)
    if base == "mv":
        return [("move", a, True) for a in pos + ([tdir] if tdir else [])]
    if base in ("ln", "cp", "install"):
        if tdir:
            dests = [tdir]
        elif base == "install" and "-d" in args:
            dests = pos
        else:
            dests = pos[-1:] if len(pos) > 1 or base != "ln" else []
        verb = {"ln": "link", "cp": "overwrite", "install": "overwrite"}[base]
        strict = base == "install" or _forces(args)
        return [(verb, d, strict) for d in dests]
    return None


def _device_findings(cmd, ctx, notes):
    """Device-path detector: refuse a command that removes, moves, links over, truncates or
    overwrites a path under /dev, /proc or /sys, or redirects into one. A path with an unresolved
    variable after a device root (/dev/$f) counts as a device path. Everything under /dev/shm is
    left alone, judged on the normalised path (so /dev/shm/../sda is not)."""
    found = []

    for verb, raw, strict in (_device_targets(cmd.words) or []):
        for val in _expand(raw, cmd.env):
            segs = _abs_segments(val, cmd.cwd, ctx.win)
            if not _is_device_path(segs) or _in_shm(segs):
                continue
            if not strict and _is_device_sink_segs(segs):
                continue
            found.append(Finding(
                "device-path " + verb,
                val.replace(UNRES, "$?"),
                "refused: a command " + verb + "s a path under /dev, /proc or /sys. "
                "Device paths are not data the gate can archive.",
                "Do not remove, move, link over, truncate or overwrite paths under "
                "/dev, /proc or /sys. For redirects, the usual sinks (/dev/null, "
                "/dev/stdout, /dev/stderr, /dev/tty, /dev/fd/N, /dev/tcp, /dev/udp) "
                "and files under /dev/shm are allowed."))

    # Redirect-based: use the targets captured by _segments() during the walk.
    for raw_target in cmd.redirect_targets:
        for val in _expand(raw_target, cmd.env):
            segs = _abs_segments(val, cmd.cwd, ctx.win)
            if _is_device_path(segs) and not _is_device_sink_segs(segs):
                found.append(Finding(
                    "device-path redirect",
                    val.replace(UNRES, "$?"),
                    "refused: a redirect creates or truncates a path under /dev, "
                    "/proc or /sys. Device paths are not data the gate can archive.",
                    "Do not redirect to paths under /dev, /proc or /sys. The usual "
                    "sinks (/dev/null, /dev/stdout, /dev/stderr, /dev/tty, "
                    "/dev/fd/N, /dev/tcp, /dev/udp) and files under /dev/shm "
                    "are allowed."))
    return found


def _positionals(args, skip_opts):
    pos = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            pos.extend(args[i + 1:])
            break
        if a.startswith("-"):
            if a in skip_opts:
                i += 1
            i += 1
            continue
        pos.append(a)
        i += 1
    return pos


def _remote_findings(cmd, ctx, notes):
    reg = ctx.registry or {}
    entries = reg.get("remote") or []
    if not entries:
        return []
    words = cmd.words
    wrappers = reg.get("wrappers") or {}
    base = os.path.basename(words[0])
    args = words[1:]
    if base in SHELLS and len(words) > 1 and os.path.basename(words[1]) in wrappers:
        base, args = wrappers[os.path.basename(words[1])], words[2:]
    elif base in wrappers:
        base, args = wrappers[base], words[1:]
    skip = set(reg.get("value_options") or ["--region", "--profile", "--output", "--endpoint-url", "--query", "--color"])
    expanded = []
    for a in args:
        expanded.extend(_expand(a, cmd.env))
    joined = " ".join(expanded)
    pos = _positionals(expanded, skip)
    found = []
    for e in entries:
        try:
            if e.get("program") != base:
                continue
            hit = False
            for pref in e.get("prefixes") or []:
                p = str(pref).split()
                if p and pos[:len(p)] == p:
                    hit = True
            if hit and not all(f in expanded for f in (e.get("require_flags") or [])):
                hit = False
            if not hit:
                continue
            rx = e.get("arg_regex")
            matched = bool(re.search(rx, joined)) if rx else True
            if not matched and UNRES in joined and (e.get("on_unresolved") == "refuse"):
                matched = True
            if not matched and UNRES in joined:
                notes.append("unresolved_remote:" + str(e.get("id")))
            if matched:
                found.append(Finding(
                    "remote delete", " ".join([base] + pos[:3]),
                    "registry entry '" + str(e.get("id")) + "' governs this resource: " + str(e.get("why") or "non-regenerable data"),
                    "Run the archive-before-delete executor instead: " + str(e.get("use_instead") or "the canonical graveyard executor for this store") + ". Those scripts archive, verify, delete and write the receipt; a hand-typed delete does only the middle step."))
        except Exception:
            notes.append("registry_entry_error:" + str(e.get("id") if isinstance(e, dict) else "?"))
    return found


def evaluate(command, ctx):
    """The verdict for one Bash command. Never raises."""
    notes = []
    try:
        if not isinstance(command, str) or not command.strip():
            return Verdict()
        if not _could_match(command, ctx):
            return Verdict()
        cmds, created = [], []
        _walk(command, dict(ctx.env), ctx.cwd, 0, False, cmds, created, ctx, notes)
        findings = []
        for c in cmds:
            if not c.remote_only:
                findings.extend(_local_findings(c, ctx, created, notes))
            findings.extend(_device_findings(c, ctx, notes))
            findings.extend(_remote_findings(c, ctx, notes))
        seen, uniq = set(), []
        for f in findings:
            k = (f.kind, f.target)
            if k not in seen:
                seen.add(k)
                uniq.append(f)
        return Verdict(uniq, notes)
    except Exception as exc:
        return Verdict([], notes + ["fail_open:" + type(exc).__name__ + ":" + str(exc)[:120]])


_PREFILTER = re.compile(
    r"(?<![\w-])(?:rm|rb|rmdir|unlink|shred|ln|mv|cp|install|truncate)(?![\w-])|delete|remove|purge|destroy|terminate|drop|sync|truncate|wipe|erase|prune|/(?:dev|proc|sys)(?![\w-])",
    re.I)


def prefilter(command):
    """Cheap, registry-free reject: the hook runs on every Bash call, and most carry none of
    these words. A pass here only means 'worth building a context for'. Loading the registry
    costs a config read per call, so THIS vocabulary is the contract: a registry prefix must
    end in a word it matches, or its entry could never fire (`--check-registry` says so)."""
    return bool(isinstance(command, str) and _PREFILTER.search(command))


def _could_match(command, ctx):
    """Context-aware reject, applied before any parsing."""
    if re.search(r"(?<![\w-])rm(?![\w-])", command):
        return True
    if re.search(r"/(?:dev|proc|sys)(?![\w-])", command):
        return True
    verbs = set()
    for e in (ctx.registry or {}).get("remote") or []:
        prefs = e.get("prefixes") if isinstance(e, dict) else None
        for pref in prefs if isinstance(prefs, list) else []:
            words = str(pref).split()
            if words:
                verbs.add(words[-1])
    return any(v in command for v in verbs)


def check_registry(registry):
    """Readable problems that would leave a registry entry inert or over-broad. An entry that
    never fires reads as coverage, so the world runs this after every registry edit."""
    entries = (registry or {}).get("remote")
    if entries is None:
        return []
    if not isinstance(entries, list):
        return ["`remote` is not a list"]
    problems = []
    for n, e in enumerate(entries):
        if not isinstance(e, dict):
            problems.append("entry #" + str(n) + " is not a mapping")
            continue
        eid = str(e.get("id") or "#" + str(n))
        if not e.get("program"):
            problems.append(eid + ": no `program`")
        prefs = e.get("prefixes")
        if not isinstance(prefs, list) or not prefs:
            problems.append(eid + ": `prefixes` must be a non-empty list")
            prefs = []
        for pref in prefs:
            words = str(pref).split()
            if not words:
                problems.append(eid + ": an empty prefix would match every call of the program")
            elif not prefilter(words[-1]):
                problems.append(eid + ": prefix `" + str(pref) + "` ends in a word the prefilter never passes, so it can never fire")
        if e.get("arg_regex"):
            try:
                re.compile(e["arg_regex"])
            except re.error:
                problems.append(eid + ": `arg_regex` does not compile")
        if not isinstance(e.get("require_flags") or [], list):
            problems.append(eid + ": `require_flags` must be a list")
        if e.get("on_unresolved") not in (None, "refuse"):
            problems.append(eid + ": `on_unresolved` may only be `refuse`")
    return problems


def main(argv=None):
    import sys
    args = list(sys.argv[1:] if argv is None else argv)
    if args != ["--check-registry"]:
        print("usage: destructive_op_gate.py --check-registry")
        return 2
    reg = load_registry()
    problems = check_registry(reg)
    if not reg:
        print("registry empty or absent: the remote detector is inert")
    for p in problems:
        print("PROBLEM: " + p)
    print("entries: " + str(len((reg or {}).get("remote") or [])) + " | problems: " + str(len(problems)))
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
