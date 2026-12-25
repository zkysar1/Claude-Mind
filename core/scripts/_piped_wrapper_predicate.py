#!/usr/bin/env python3
"""Shared predicate for the piped-wrapper enforcement triad -- THE SINGLE SOURCE OF TRUTH.

Refuse a close, gate or store-write wrapper piped into a trimming reader (head, tail, grep, sed, awk, cut), which cuts the wrapper off with SIGPIPE or replaces its exit status

Imported by BOTH piped-wrapper-gate.py (Layer A, write-time) and piped-wrapper-audit.py
(Layer C, detective). Do NOT inline this logic in either caller: the two layers
drifting apart is the specific defect this split prevents -- a gate and its
detective that disagree will each report the corpus clean for a different
half of it.

Filed under g-115-14082.

WHAT IT REFUSES. A pipeline whose PRODUCER stage runs a listed wrapper (a script, reached
directly or through bash/sh/py/python/timeout/time/env/nice/..., or through bash -c / eval) and
whose stdout is still on the pipe, with a trimming reader (head, tail, grep, sed, awk, cut)
in ANY later stage. Three harms, all measured (guard-3257, guard-3293, guard-4361, guard-6457):
head (or an early-exiting grep/sed/awk) closes the pipe and the wrapper takes SIGPIPE mid-write
(rc 141, or Python's 120); every trimming reader replaces the wrapper's exit status with its own;
a wrapper that cold-starts the daemon hands it the pipe's write end and the call never returns.

WHAT IT DOES NOT REFUSE. The wrapper as the LAST stage (echo JSON | wm-append.sh ...), a wrapper whose
stdout is redirected off the pipe, a script merely NAMED as an argument (cat X.sh | head, grep
-n x X.sh | head), quoted text, comments and heredoc bodies, bash -n, and --help / -h / --usage.
"""

from __future__ import annotations

import os
import re

try:
    from _store_write_cat_predicate import STORE_WRITE_WRAPPERS as _SIBLING_WRITE
except Exception:  # a missing sibling narrows coverage; it must never break the gate
    _SIBLING_WRITE = frozenset()

OVERRIDE_TOKEN = "PIPED_WRAPPER_OVERRIDE"

MAX_TEXT = 200_000
MAX_DEPTH = 3

TRIMMERS = frozenset({"head", "tail", "grep", "egrep", "fgrep", "rg", "sed", "awk", "gawk", "mawk", "cut"})

# Close and gate wrappers: refusing is their job, and a refusal prints its usage error and a RECOVERY command at
# the HEAD of stdout, so ANY trimming reader hides it (guard-3257, guard-6457, guard-1185, guard-1150). The two
# test runners are here because a close transitively runs a suite and what the pipe eats is the VERDICT.
CLOSE_GATE_WRAPPERS = frozenset({
    "iteration-close.sh", "recurring-close.sh", "verify-preflight.sh", "run-full-suite.sh",
    "run-scoped-suite.sh", "domain-suite-gate.py", "run-domain-tests.sh",
})

# Store-write wrappers: only a reader that EXITS EARLY is refused, because that is what manufactures a failure
# out of a landed write (SIGPIPE, rc 141 or 120) and gets it re-run and double-applied (guard-3293). The base
# list is the store-write gate's own (SSOT); the extras are wrappers the record measured losing their result:
# the claim commands ( notes: zeta 2026-11-18), iteration-push.sh and utilization-feedback.sh (echo
# 2026-11-04), iteration-open.sh --dispose (alpha 2026-11-16), the two counter incrementers (guard-3293).
# "script.ext:token" scopes an entry to one subcommand (or one --flag) of a multi-mode script.
WRITE_WRAPPERS = frozenset(_SIBLING_WRITE | {
    "guardrails-increment.sh", "reasoning-bank-increment.sh", "aspirations-claim.sh", "aspirations-release.sh",
    "utilization-feedback.sh", "iteration-push.sh", "iteration-open.sh:--dispose", "worker_execute.py:claim-top",
})

_SHELLS = frozenset({"bash", "sh", "zsh", "dash", "ksh"})
_LAUNCHERS = frozenset({"timeout", "time", "exec", "env", "nice", "nohup", "sudo", "command", "builtin",
                        "stdbuf", "ionice", "setsid"})
_RESERVED = frozenset({"if", "then", "elif", "else", "while", "until", "do", "!", "{", "}", "coproc"})
_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_DURATION = re.compile(r"^\d+(?:\.\d+)?[smhd]?$")
_HEREDOC = re.compile(r"(?<!<)<<(?!<)(-?)\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\2")


def _strip_heredocs(text):
    """Drop heredoc bodies: they are data (or a script the command never pipes), not pipelines."""
    if "<<" not in text:
        return text
    out, pending = [], []
    for line in text.split("\n"):
        if pending:
            dash, tag = pending[0]
            probe = line.lstrip("\t") if dash else line
            if probe.rstrip("\r") == tag:
                pending.pop(0)
            continue
        out.append(line)
        pending.extend((m.group(1) == "-", m.group(3)) for m in _HEREDOC.finditer(line))
    return "\n".join(out)


def _match_paren(text, i):
    """Index of the ')' that closes the '(' at text[i]; len(text) when none does."""
    depth, n, j = 0, len(text), i
    while j < n:
        c = text[j]
        if c == "\\":
            j += 2
            continue
        if c == "'":
            k = text.find("'", j + 1)
            j = n if k < 0 else k + 1
            continue
        if c == '"':
            j += 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            j += 1
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return j
        j += 1
    return n


def _subst(text, i, nested):
    """text[i] opens a command substitution ($( or <( or >( or a backtick). Queue its body; return (raw, next index)."""
    if text[i] == "`":
        k = text.find("`", i + 1)
        k = len(text) if k < 0 else k
        nested.append(text[i + 1:k])
        return text[i:k + 1], k + 1
    k = _match_paren(text, i + 1)
    inner = text[i + 2:k]
    if not inner.startswith("("):  # $(( arithmetic )) is not a command
        nested.append(inner)
    return text[i:k + 1], k + 1


def _double_quoted(text, i, cur, nested):
    """Read a double-quoted span starting after its opening quote; append its text to cur; return the next index."""
    n, buf = len(text), []
    while i < n:
        c = text[i]
        if c == '"':
            cur.append("".join(buf))
            return i + 1
        if c == "\\" and i + 1 < n:
            buf.append(text[i + 1] if text[i + 1] in '"\\$`' else "\\" + text[i + 1])
            i += 2
            continue
        if c == "`" or (c == "$" and text.startswith("$(", i)):
            raw, i = _subst(text, i, nested)
            buf.append(raw)
            continue
        buf.append(c)
        i += 1
    cur.append("".join(buf))
    return i


def _tokenize(text, nested):
    """Shell words, operators and redirections. Quoted text is read as DATA (an operator inside quotes is not one),
    except that command substitutions and bash -c / eval bodies are queued in nested for their own scan."""
    toks, cur, has = [], [], False
    i, n = 0, len(text)

    def flush():
        nonlocal cur, has
        if has:
            toks.append(("w", "".join(cur)))
        cur, has = [], False

    while i < n:
        c = text[i]
        if c == "\\":
            if i + 1 < n and text[i + 1] != "\n":
                cur.append(text[i + 1])
                has = True
            i += 2
        elif c == "'":
            k = text.find("'", i + 1)
            k = n if k < 0 else k
            cur.append(text[i + 1:k])
            has = True
            i = k + 1
        elif c == '"':
            i = _double_quoted(text, i + 1, cur, nested)
            has = True
        elif c == "`" or (c == "$" and text.startswith("$(", i)) or (c in "<>" and text.startswith("(", i + 1)):
            raw, i = _subst(text, i if c != "<" and c != ">" else i + 1, nested) if c in "<>" else _subst(text, i, nested)
            cur.append(raw)
            has = True
        elif c == "$" and text.startswith("${", i):
            k = text.find("}", i)
            k = n - 1 if k < 0 else k
            cur.append(text[i:k + 1])
            has = True
            i = k + 1
        elif c == "#" and not has:
            k = text.find("\n", i)
            i = n if k < 0 else k
        elif c in " \t\r":
            flush()
            i += 1
        elif c == "\n":
            flush()
            toks.append(("op", "\n"))
            i += 1
        elif c in "()":
            flush()
            i += 1
        elif c == ";":
            flush()
            toks.append(("op", ";"))
            i += 2 if text.startswith(";;", i) else 1
        elif c == "|":
            flush()
            two = text[i:i + 2]
            toks.append(("op", two if two in ("||", "|&") else "|"))
            i += 2 if two in ("||", "|&") else 1
        elif c == "&" and text.startswith("&>", i):
            flush()
            op = "&>>" if text.startswith("&>>", i) else "&>"
            toks.append(("r", "", op, None))
            i += len(op)
        elif c == "&":
            flush()
            toks.append(("op", "&&" if text.startswith("&&", i) else "&"))
            i += 2 if text.startswith("&&", i) else 1
        elif c in "<>":
            fd = ""
            if has and "".join(cur).isdigit():
                fd, cur, has = "".join(cur), [], False
            else:
                flush()
            if c == ">":
                op = next((o for o in (">>", ">&", ">|") if text.startswith(o, i)), ">")
            else:
                op = next((o for o in ("<<<", "<<-", "<<", "<&") if text.startswith(o, i)), "<")
            i += len(op)
            tgt = None
            if op in (">&", "<&"):
                m = re.match(r"\d+|-", text[i:i + 8])
                if m:
                    tgt = m.group(0)
                    i += len(tgt)
            toks.append(("r", fd, op, tgt))
        else:
            cur.append(c)
            has = True
            i += 1
    flush()
    return toks


def _pipelines(toks):
    """Group tokens into pipelines; each is a list of stages {'words': [...], 'redirs': [(fd, op, target)]}."""
    pipes, stages, words, redirs = [], [], [], []
    pending, after_op = None, False

    def close_stage():
        nonlocal words, redirs
        if words or redirs:
            stages.append({"words": words, "redirs": redirs})
        words, redirs = [], []

    def close_pipe():
        nonlocal stages
        close_stage()
        if stages:
            pipes.append(stages)
        stages = []

    for t in toks:
        if t[0] == "w":
            if pending is not None:
                redirs.append((pending[0], pending[1], t[1]))
                pending = None
            else:
                words.append(t[1])
            after_op = False
        elif t[0] == "r":
            if t[3] is None:
                pending = (t[1], t[2])
            else:
                redirs.append((t[1], t[2], t[3]))
        elif t[1] in ("|", "|&"):
            close_stage()
            after_op = True
        elif t[1] == "\n":
            if not after_op:
                close_pipe()
        else:
            close_pipe()
            after_op = t[1] in ("&&", "||")
    close_pipe()
    return pipes


def _base(word):
    b = os.path.basename(word.rstrip("/"))
    if b.endswith(".exe"):
        b = b[:-4]
    return "python3" if re.fullmatch(r"python[0-9.]*|py", b) else b


def _resolve(words):
    """(kind, name, args) of the command a stage runs. kind: 'script' (a .sh/.py path, reached through any launcher),
    'shell-c' (bash -c / eval: args[0] is the body), 'cmd' (anything else), 'empty'."""
    n, i = len(words), 0
    while i < n:
        w = words[i]
        if _ASSIGN.match(w) or w in _RESERVED:
            i += 1
            continue
        b = _base(w)
        if b == "eval":
            return ("shell-c", b, [" ".join(words[i + 1:])])
        if b in _SHELLS or b == "python3":
            j = i + 1
            while j < n and words[j].startswith("-") and words[j] != "-":
                f = words[j]
                if b == "python3":
                    if f == "-m":
                        return ("cmd", "python-m", words[j + 1:j + 2])
                    if re.fullmatch(r"-[A-Za-z]*c", f):
                        return ("cmd", "python-c", [])
                else:
                    if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", f):
                        return ("shell-c", b, [words[j + 1] if j + 1 < n else ""])
                    if re.fullmatch(r"-[A-Za-z]*n[A-Za-z]*", f):
                        return ("cmd", "bash-n", [])
                    if f in ("-o", "+o", "-O"):
                        j += 1
                j += 1
            i = j
            continue
        if b in _LAUNCHERS or w.startswith("-") or _DURATION.match(w):
            i += 1
            continue
        return ("script" if b.endswith((".sh", ".py")) else "cmd", b, words[i + 1:])
    return ("empty", "", [])


def _stdout_off_pipe(redirs):
    """True when the stage's stdout goes to a file, /dev/null or stderr, so nothing the wrapper prints reaches the pipe."""
    for fd, op, tgt in redirs:
        if op in ("&>", "&>>"):
            return True
        if fd in ("", "1") and op in (">", ">>", ">|"):
            return True
        if fd in ("", "1") and op == ">&" and tgt != "1":
            return True
    return False


def _stage_scripts(stage, depth):
    kind, name, args = _resolve(stage["words"])
    if kind == "script":
        return [(name, args)]
    if kind == "shell-c" and depth < MAX_DEPTH:
        out = []
        for pipe in _pipelines(_tokenize(_strip_heredocs(args[0]), [])):
            for st in pipe:
                out.extend(_stage_scripts(st, depth + 1))
        return out
    return []


def scan_pipes(text, depth=0):
    """Every (script, script_args, trimmer, trimmer_args) where a script stage whose stdout is on the pipe feeds a
    trimming reader in a later stage of the same pipeline. Not filtered by wrapper lists: the measurement uses it raw."""
    hits, nested = [], []
    for stages in _pipelines(_tokenize(_strip_heredocs(text), nested)):
        for st in stages:
            kind, _name, args = _resolve(st["words"])
            if kind == "shell-c":
                nested.append(args[0])
        for i, st in enumerate(stages[:-1]):
            if _stdout_off_pipe(st["redirs"]):
                continue
            scripts = _stage_scripts(st, depth)
            if not scripts:
                continue
            for later in stages[i + 1:]:
                kind, name, targs = _resolve(later["words"])
                if kind == "cmd" and name in TRIMMERS:
                    hits.extend((s, a, name, targs) for s, a in scripts)
    if depth < MAX_DEPTH:
        for body in nested:
            hits.extend(scan_pipes(body, depth + 1))
    return hits


_RUNS_BARE = frozenset({"iteration-push.sh"})  # a bare call does the work; every other write wrapper needs arguments


def _subcommand(args):
    return next((a for a in args if not a.startswith("-")), "")


def classify(script, args):
    """'close/gate', 'store-write' or None for one script invocation."""
    if any(a in ("--help", "-h", "--usage", "--dry-run") for a in args):
        return None  # a usage or dry-run read mutates nothing
    keys = {script, script + ":" + _subcommand(args)} | {script + ":" + a for a in args if a.startswith("--")}
    if keys & CLOSE_GATE_WRAPPERS:
        return "close/gate"  # a bare run-full-suite.sh runs the suite, so no bare-call exemption here
    if keys & WRITE_WRAPPERS:
        return None if not args and script not in _RUNS_BARE else "store-write"  # a bare write wrapper prints its usage
    return None


def early_exit(name, args):
    """True when this reader can stop before the writer is done, which is what hands the writer a SIGPIPE.
    head always (bar the negative-count form, which reads to EOF); grep -q/-l/-m; sed with a q command; awk with exit.
    tail, cut and a plain grep/sed/awk read every byte, so they replace the status but never cut the writer off."""
    if name == "head":
        return not re.search(r"(?:^|\s)(?:-n\s*|--lines=)-\d", " ".join(args))
    if name in ("grep", "egrep", "fgrep", "rg"):
        return any(a in ("--quiet", "--silent") or a.startswith("--max-count") or re.fullmatch(r"-[A-Za-z]*[qlm][A-Za-z0-9]*", a)
                   for a in args)
    if name == "sed":
        scripts = [b for a, b in zip(args, args[1:]) if a == "-e"] + [a for a in args if not a.startswith("-")]
        return any(re.search(r"(?:^|[;{}\s/\d$])[qQ]\d*\s*(?:$|[;}])", s) for s in scripts)
    if name in ("awk", "gawk", "mawk"):
        return any(re.search(r"\bexit\b", a) for a in args)
    return False


# A refused call runs none of its commands, and the refusal says so: in judged run 6 (2026-12-24) a Mind whose refused call
# held three repeated only the piped one, and its closing step never ran. The mkdir is part of the advice because a session has
# no scratch folder until something makes it, and a redirect into a missing folder doesn't run the wrapper either.
_FIX = (
    "Run the whole call again, with the wrapper redirected to a file that you then read: "
    "F=agents/$MIND_AGENT/temp/scratch/$MIND_SID/<name>.log; mkdir -p \"${F%/*}\"; "
    "<the wrapper's command> > \"$F\" 2>&1; rc=$?; "
    "tail -n 40 \"$F\". Judge a close or a write by re-reading the record, never by the pipe's status. "
    "Override (a command that only QUOTES this shape, or a genuine exception, with the reason): include "
    + OVERRIDE_TOKEN + "."
)


def decide(payload_text: str) -> str | None:
    """Return a human-readable REASON to refuse, or None to allow.

    Pure: no I/O, no clock, no cwd. Never raises (an exception is an allow, which reads like a clean corpus).
    """
    try:
        if not payload_text or "|" not in payload_text or len(payload_text) > MAX_TEXT:
            return None
        for script, args, trimmer, targs in scan_pipes(payload_text):
            cls = classify(script, args)
            if cls == "close/gate":
                return (
                    f"REFUSED: {script} (a close/gate wrapper) is piped into {trimmer}, so none of the commands in this "
                    "call ran. Its refusal prints the usage error and a RECOVERY command at the head of stdout and exits "
                    "non-zero, and the pipe destroys both: "
                    "the window drops the head and the pipe's status replaces the wrapper's, so a refused or "
                    "half-applied close reads as success (guard-3257, guard-6457, guard-1185). head also hands the "
                    "wrapper a SIGPIPE mid-close (rc 141), and a wrapper that cold-starts the daemon can hang the "
                    "call on the pipe (guard-4361). " + _FIX
                )
            if cls == "store-write" and early_exit(trimmer, targs):
                return (
                    f"REFUSED: {script} (a store-write wrapper) is piped into {trimmer}, so none of the commands in this "
                    f"call ran. {trimmer} can exit before the wrapper has finished. "
                    "The wrapper then takes SIGPIPE (rc 141, Python's 120) AFTER its write "
                    "landed, the pipeline reports a failure, and the reflex is to re-run it: the second run "
                    "double-applies (guard-3293). " + _FIX
                )
        return None
    except Exception:
        return None
