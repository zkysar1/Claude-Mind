"""Shared predicate: a leading-bounded-wildcard ``grep -o`` over a world JSONL store ().

The shape::

    grep -o ".\\{0,260\\}<literal>.\\{0,60\\}" "$WORLD_PATH/aspirations.jsonl"

guard-7453 records the hazard. Every record in these stores is ONE line of thousands
of characters, and ``-o`` needs exact match extents, so a pattern that OPENS with a
bounded wildcard makes the engine retry every start offset of every line. On the
28.5 MB world aspirations store that ran for tens of minutes. A tool timeout does not
bound it (the harness moves a timed-out foreground command to the background), and a
stopped scan keeps its read handle, so every ``os.replace`` on the store then fails
(WinError 5 on Windows) for every writer on the box.

WHY A GATE RATHER THAN A SECOND PROSE ARTIFACT. guard-7453 was encoded at
2026-09-27T04:41 and its own author ran the shape again at 15:38Z, 11 hours later,
in the same session, after a context compaction. The prose guardrail did not
survive the compaction; a PreToolUse predicate reads the command and does not need
the realization the guardrail exists to supply (the argument of
_mutation_proof_predicate.py, which this file follows).

PARSES, DOES NOT GREP (rb-9842). A textual match would fire on commit messages,
echoed notes and heredoc documentation that merely QUOTE the shape, including this
module's own docstring. So the command is tokenized with shlex, split into simple
commands, and only a simple command whose COMMAND WORD is grep/egrep/rg is examined.
A quoted message is one token and can never be a command word.

SCOPE, stated so a miss is not mistaken for coverage. Covered: grep/egrep/rg with
-o/--only-matching whose pattern opens with ``.{lo,hi}`` (ERE, PCRE, rg) or
``.\\{lo,hi\\}`` (BRE) and that names a ``.jsonl`` file under the world directory
by ``$WORLD_PATH`` / ``$WORLD_DIR``, the virtual ``world/`` prefix, or the real
world root from the environment -- directly, or through a variable assigned earlier
in the SAME command (``F="$WORLD_PATH/x.jsonl"; grep -o ... "$F"``). Shell state does
not survive between Bash calls, so that is the only way a variable reaches a grep.
NOT covered: a directory operand (``grep -r`` or ``rg`` over the world root), a
store reached through ``cat``/``<``, a command hidden inside ``bash -c``/``eval``/
backticks or a nested quote, a path set by ``for`` or ``$(...)``, and sed/awk/python
doing the same scan. A leading bounded character class (``[^"]{0,N}``) IS covered
since g-115-13558, over a world store; the same lead over a session transcript is not. It is a tripwire for the measured shape and its direct respellings, not
a regex-cost analyzer.

MEASURED against recorded traffic (2026-10-22): 149,742 Bash commands from 24
sessions, replayed through find_violation with the real world root. 4,251 passed
the cheap prefilter; 14 were refused, in 5 sessions, and each was read: all 14 are
the shape (aspirations and archive stores, the reasoning bank, board channel
files). Textual forms caught 10; variable resolution added 4 that a purely textual
gate missed. A looser detector found 18 further look-alikes the gate approved: 14
scan session transcripts or logs (outside the world; rb-13206 covers those by
prose), 2 are this work's own test text, 1 has a non-leading pattern, and 1 greps
inside a nested quote.

Fixed-string scans (``-F``) are never refused: the braces are literal text there.
"""

import os
import re
import shlex

try:
    # A heredoc body is DATA, not a command (the same reason the sibling predicates
    # import it): notes written via `cat > f <<EOF` that describe the shape must
    # not fire. One implementation, shared; an interpreter-fed body is kept.
    from _embedded_block_predicate import _strip_heredoc_bodies
except Exception:  # pragma: no cover - fail open, never break the hook
    def _strip_heredoc_bodies(text):
        return text

try:
    # The canonical path normalizer the L1 path hooks use (drive letters,
    # backslashes). Without it only the textual forms below can match.
    from _path_roots import is_under, norm_path
except Exception:  # pragma: no cover - fail open
    is_under = norm_path = None

GUARD = "guard-7453"

_GREP_FAMILY = frozenset({"grep", "egrep", "rg"})
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# Words that may sit in front of the grep without making it another command:
# `timeout 60 grep ...`, `env LC_ALL=C grep ...`, `nice -n 10 grep ...`.
_PREFIX_WORDS = frozenset({
    "command", "exec", "env", "nice", "nohup", "time", "timeout", "stdbuf",
    "!", "{", "if", "then", "elif", "else", "while", "until", "do",
})
_DURATION_RE = re.compile(r"^\d+(?:\.\d+)?[smhd]?$")
# Control operators, plus ( and ) so a subshell or `$(...)` body starts a command.
_SEPARATORS = frozenset({";", ";;", "&&", "||", "|", "|&", "&", "(", ")"})
# `>`, `>>`, `<`, `<<`, `<<<`, `>&`, `&>`, `&>>`, `>|`. shlex splits `2>&1` into
# `2`, `>&`, `1`, so a digit in front of one of these is a file-descriptor prefix.
_REDIRECT_RE = re.compile(r"^(?:&>>?|[<>]+&?|>\|)$")

# Options whose value is a SEPARATE token (or glued to a short cluster). Per tool:
# `-r` is recursion for grep but the replacement text for rg, `-E` is extended
# regexp for grep but the encoding for rg. Incomplete is safe: a mis-parsed
# exotic command is a miss, never a false refusal.
_GREP_SHORT_VALUE = frozenset("efmABCdD")
_RG_SHORT_VALUE = frozenset("ABCdeEfgjmMrtT")
_GREP_LONG_VALUE = frozenset({
    "--after-context", "--before-context", "--binary-files", "--context",
    "--devices", "--directories", "--exclude", "--exclude-dir", "--exclude-from",
    "--group-separator", "--include", "--label", "--max-count",
})
_RG_LONG_VALUE = frozenset({
    "--after-context", "--before-context", "--color", "--context", "--encoding",
    "--glob", "--iglob", "--max-columns", "--max-count", "--max-depth",
    "--max-filesize", "--replace", "--threads", "--type", "--type-not",
})

# A pattern that OPENS with a bounded wildcard. `{,N}` is valid ERE, hence `\d*`;
# `{N,}` is unbounded and is not this hazard, hence the required upper bound.
# ERE/PCRE/rg spell the quantifier `{lo,hi}`; BRE spells it `\{lo,hi\}`, and in
# BRE a bare `{` is a literal, so the dialect decides which spelling is a quantifier.
#
# The lead is a dot OR a bracket expression (``[^"]``):  / guard-2602 -- the
# bounded character class is the SLOW form on a world store, so it is the same hazard.
_LEAD_CLASS = r"(?:\.|\[\^?\]?[^\]]*\])"
_LEAD_ERE_RE = re.compile(r"^" + _LEAD_CLASS + r"\{\d*,\d+\}")
_LEAD_BRE_RE = re.compile(r"^" + _LEAD_CLASS + r"\\\{\d*,\d+\\\}")

# `$WORLD_PATH/x`, `${WORLD_PATH}/x`, and the WORLD_DIR spelling skill text also uses.
_WORLD_VAR_RE = re.compile(r"^\$(?:\{(?:WORLD_PATH|WORLD_DIR)\}|(?:WORLD_PATH|WORLD_DIR))(?=/)")
_VAR_REF_RE = re.compile(r"\$\{(\w+)\}|\$(\w+)")
_ASSIGN_WORDS = frozenset({"export", "readonly", "declare", "typeset", "local"})


def _tokenize(command):
    """Tokens with shell operators standalone and each newline as a ``;``.

    ``punctuation_chars`` makes ``;`` and ``&&`` standalone tokens without
    reaching inside quotes, so ``git commit -m "a; grep -o ..."`` stays one message
    token. Newlines are command boundaries that shlex eats as whitespace; the
    apportioning below (embedded newlines in a quoted token are NOT boundaries) is
    the measured fix described in git-hook-bypass-gate._tokenize.
    """
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        lex.commenters = ""
        out = []
        prev_line = lex.lineno
        for tok in lex:
            out.append(tok)
            if lex.lineno > prev_line:
                if (lex.lineno - prev_line) - tok.count("\n") > 0:
                    out.append(";")
                prev_line = lex.lineno
        return out
    except ValueError:
        return None  # unbalanced quotes: out of reach, approve


def _simple_commands(tokens):
    cmds, cur = [], []
    for tok in tokens:
        if tok in _SEPARATORS:
            if cur:
                cmds.append(cur)
            cur = []
        else:
            cur.append(tok)
    if cur:
        cmds.append(cur)
    return cmds


def _strip_redirects(cmd):
    """Drop redirection operators, their target word, and a leading fd digit."""
    out = []
    i = 0
    while i < len(cmd):
        tok = cmd[i]
        if tok.isdigit() and i + 1 < len(cmd) and _REDIRECT_RE.match(cmd[i + 1]):
            i += 1
        elif _REDIRECT_RE.match(tok):
            i += 2
        else:
            out.append(tok)
            i += 1
    return out


def _expand(token, variables):
    """Substitute ``$NAME`` / ``${NAME}`` for names assigned earlier in the command."""
    if "$" not in token or not variables:
        return token
    return _VAR_REF_RE.sub(lambda m: variables.get(m.group(1) or m.group(2), m.group(0)), token)


def _record_assignments(cmd, variables):
    """Remember the ``NAME=value`` words of an assignment-only command.

    Shell state does not survive between Bash calls, so a variable a grep names
    must be assigned in the SAME command (``F="$WORLD_PATH/x.jsonl"; grep ... "$F"``,
    measured in recorded traffic). A prefix assignment (``F=x grep ...``) belongs to
    that command's environment, not to its own operands, and is not recorded.
    """
    words = cmd[1:] if cmd and cmd[0] in _ASSIGN_WORDS else cmd
    if words and all(_ENV_ASSIGN_RE.match(tok) for tok in words):
        for word in words:
            name, _, value = word.partition("=")
            variables[name] = _expand(value, variables)


def _tool_name(tok):
    name = tok.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name[:-4] if name.endswith(".exe") else name


def _grep_invocation(cmd):
    """``(tool, argv)`` when ``cmd``'s command word is grep/egrep/rg, else None."""
    for i, tok in enumerate(cmd):
        if (_ENV_ASSIGN_RE.match(tok) or tok in _PREFIX_WORDS
                or tok.startswith("-") or _DURATION_RE.match(tok)):
            continue
        name = _tool_name(tok)
        return (name, cmd[i + 1:]) if name in _GREP_FAMILY else None
    return None


def _parse_grep(tool, argv):
    """Pull the facts this predicate needs out of a grep/egrep/rg argv.

    Returns None when the pattern cannot be known (it comes from a ``-f`` file or
    is absent), else a dict: only_matching, fixed, extended, patterns, operands.
    """
    is_rg = tool == "rg"
    short_value = _RG_SHORT_VALUE if is_rg else _GREP_SHORT_VALUE
    long_value = _RG_LONG_VALUE if is_rg else _GREP_LONG_VALUE
    only = fixed = pattern_file = False
    extended = is_rg or tool == "egrep"
    patterns, positional = [], []
    i = 0
    while i < len(argv):
        tok = argv[i]
        i += 1
        if tok == "--":
            positional.extend(argv[i:])
            break
        if tok.startswith("--"):
            name, eq, val = tok.partition("=")
            if name == "--only-matching":
                only = True
            elif name == "--fixed-strings":
                fixed = True
            elif name in ("--extended-regexp", "--perl-regexp"):
                extended = True
            elif name == "--regexp":
                if eq:
                    patterns.append(val)
                elif i < len(argv):
                    patterns.append(argv[i])
                    i += 1
            elif name == "--file":
                pattern_file = True
                i += 0 if eq else 1
            elif name in long_value and not eq:
                i += 1
            continue
        if tok.startswith("-") and len(tok) > 1:
            j = 1
            while j < len(tok):
                c = tok[j]
                j += 1
                if c == "o":
                    only = True
                elif c == "F":
                    fixed = True
                elif c in "EP":
                    extended = True
                if c in short_value:
                    val = tok[j:]
                    if not val and i < len(argv):
                        val = argv[i]
                        i += 1
                    if c == "e":
                        patterns.append(val)
                    elif c == "f":
                        pattern_file = True
                    break
            continue
        positional.append(tok)
    if pattern_file and not patterns:
        return None
    if not patterns:
        if not positional:
            return None
        patterns, positional = [positional[0]], positional[1:]
    return {"only_matching": only, "fixed": fixed, "extended": extended,
            "patterns": patterns, "operands": positional}


def _opens_with_bounded_wildcard(pattern, extended):
    return bool((_LEAD_ERE_RE if extended else _LEAD_BRE_RE).match(pattern))


def _real_world_root():
    """The world directory from the environment, normalized, or ''."""
    if norm_path is None:
        return ""
    return norm_path(os.environ.get("WORLD_PATH") or os.environ.get("WORLD_DIR") or "")


def _is_world_jsonl(token, world_root):
    """True when ``token`` names a ``.jsonl`` file under the world directory."""
    last = token.replace("\\", "/").rsplit("/", 1)[-1]
    if not last.endswith(".jsonl"):
        return False
    if _WORLD_VAR_RE.match(token) or token.startswith(("world/", "./world/")):
        return True
    return bool(world_root and is_under is not None and is_under(norm_path(token), world_root))


def find_violation(command, world_root=None):
    """Return a finding dict when ``command`` is the refused shape, else None.

    None means NO affirmative match: callers say nothing (guard-2655). Every
    error path is also None, because a broken predicate must approve.
    """
    if not command or not isinstance(command, str):
        return None
    # Cheap exit on the overwhelming majority of Bash calls: a refused command
    # must name a `.jsonl` operand and spell a `{lo,hi}` quantifier.
    if ".jsonl" not in command or "{" not in command:
        return None
    tokens = _tokenize(_strip_heredoc_bodies(command))
    if not tokens:
        return None
    root = _real_world_root() if world_root is None else world_root
    variables = {}
    for cmd in _simple_commands(tokens):
        cmd = _strip_redirects(cmd)
        _record_assignments(cmd, variables)
        hit = _grep_invocation(cmd)
        if not hit:
            continue
        tool, argv = hit
        parsed = _parse_grep(tool, [_expand(tok, variables) for tok in argv])
        if not parsed or not parsed["only_matching"] or parsed["fixed"]:
            continue
        bad = [p for p in parsed["patterns"]
               if _opens_with_bounded_wildcard(p, parsed["extended"])]
        if not bad:
            continue
        for operand in parsed["operands"]:
            if _is_world_jsonl(operand, root):
                return {"tool": tool, "pattern": bad[0], "target": operand, "guard": GUARD}
    return None


def deny_text(finding):
    """The refusal: what was seen, the mechanism, the three anchored alternatives.

    CONCATENATED, NOT .format()/%-formatted (guard-3803): the examples carry
    literal braces, a formatter raises on them, and the gate's fail-open would
    turn the refusal into an approval with nothing reporting an error.
    """
    return (
        "BLOCKED by leading-wildcard-grep-gate (" + finding["guard"] + "): this `"
        + finding["tool"] + " -o` pattern opens with a bounded wildcard ("
        + finding["pattern"][:40] + ") and scans a world JSONL store ("
        + finding["target"] + ").\n\n"
        "MECHANISM: every record in these stores is ONE line of thousands of "
        "characters and -o needs exact match extents, so a leading `.{0,N}` makes "
        "the regex engine retry every start offset of every line - tens of minutes "
        "on the 28.5 MB aspirations store. A tool timeout does not bound it (the "
        "harness moves a timed-out foreground command to the background), and a "
        "stopped scan keeps its read handle, so on Windows every write to that "
        "store then fails with WinError 5 for every session on the box. The author "
        "of guard-7453 ran this exact shape 11 hours after encoding it.\n\n"
        "Use one of these instead (the first two keep the grep):\n"
        "  1. Trailing context only - anchor on the literal, no leading wildcard:\n"
        "       grep -o '<literal>.\\{0,60\\}' <file>\n"
        "  2. Byte offsets, then slice only the bytes you need:\n"
        "       grep -obF '<literal>' <file>\n"
        "       tail -c +<offset> <file> | head -c <n>\n"
        "  3. For goal text, ask the store reader:\n"
        "       bash core/scripts/aspirations-query.sh --description-contains <text>\n"
        "A fixed-string scan (grep -F) is never refused. See guard-7453 and "
        "guard-2602."
    )
