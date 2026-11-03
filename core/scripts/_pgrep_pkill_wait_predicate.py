"""Shared predicate for the pgrep/pkill wait-loop gate (goal ).

Two questions about one Bash command string:

* ``find_violation`` -- does a loop in it poll ``pgrep -f PAT`` / ``pkill -f PAT``
  with a PAT that matches the command's OWN text? (hard refusal)
* ``find_unbounded_wait`` -- does a ``while``/``until`` loop in it ``sleep`` with
  no deadline and no counter? (advisory only)

THE MECHANISM, MEASURED on the Claude Code Bash tool (alpha, 2026-11-02). The shell
that runs a Bash call is ``/bin/bash -c ... eval '<the whole command>'``, so the
command text sits in that shell's own command line, and ``pgrep -f``/``pkill -f``
match it like any other process. Probed with a literal that appears only in the
probe's own text: a bare literal matched (rc 0); the bracket idiom ``[x]yz`` ALONE
did not (rc 1); an escaped dot ``foo\\.x`` did not; ``-x`` exact did not; but the
bracket idiom matched as soon as the unbracketed literal was also spelled anywhere
else in the same command (rc 0). A loop on a self-matching pgrep never ends
(``while pgrep``) or ends at once (``until pgrep``): the 26 h zeta wedge.

So the test is not "is there a bracket" but "does the pattern, read as a regular
expression, match the command text", which is what pgrep itself will do. The
backtest (guard-3346) over the 157,543 distinct Bash commands in this box's
transcripts is recorded on the goal's closure note.

PARSES, DOES NOT TEXT-MATCH (rb-9842). shlex tokenizes, simple commands are split,
and only a command whose COMMAND WORD is pgrep/pkill, inside a loop, is examined.
Quoted prose cannot trip it; heredoc bodies that are written rather than executed
are removed first; ``bash -c '<script>'`` is read one level down.

NOT COVERED, stated so a miss is not mistaken for coverage: a pattern held in a
shell variable (``pgrep -f "$PAT"`` with ``PAT=literal`` spelled in the same
command self-matches, and this predicate cannot see it), a pgrep outside a loop
(its own use is legitimate and g-115-3398 names it a negative case), a pgrep that
is only a ``for`` word list (``for p in $(pgrep -f X); do``: the list is bounded
and the self-match pads it by one pid, which is not a wait), and any form the
tokenizer cannot parse.

DENY, NOT ADVISORY, for the reason silent-zero-gate.py records: a non-blocking
PreToolUse hook reaches the model only through ``permissionDecision: "allow"``,
which would short-circuit the sibling DENY gates on this matcher.

FAIL-OPEN contract (CRITICAL -- do not change without revisiting the trade): any
parse or logic error means no finding. A broken gate is recoverable; a fail-closed
gate would block legitimate Bash calls and stall autonomous loops.

OVERRIDE: ``PGPLOP_GATE_OVERRIDE="<why this cannot self-match>"`` anywhere in the
command, as a whole shell word with a non-empty reason, clears one command.
"""

import re
import shlex

try:
    from _embedded_block_predicate import _strip_heredoc_bodies
except Exception:  # without the shared helper: no heredoc stripping, never no gate
    def _strip_heredoc_bodies(text):
        return text

GUARD = "guard-1238"
OVERRIDE_TOKEN = "PGPLOP_GATE_OVERRIDE"
TOOLS = frozenset({"pgrep", "pkill"})
MAX_COMMAND_CHARS = 200_000
MAX_PATTERN_CHARS = 500

_SHELLS = frozenset({"bash", "sh", "zsh", "dash", "ksh"})
_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_LEAD = frozenset({"!", "{", "}", "if", "then", "elif", "else", "fi", "while", "until", "do", "done"})
_WRAPPERS = frozenset({"command", "exec", "env", "nice", "nohup", "time", "timeout", "stdbuf", "builtin"})
_DURATION_RE = re.compile(r"^\d+(?:\.\d+)?[smhd]?$")
_SEPARATORS = frozenset({";", ";;", ";&", ";;&", "&&", "||", "|", "|&", "&", "(", ")"})
_REDIRECT_RE = re.compile(r"^(?:&>>?|[<>]+&?|>\|)$")
# shlex hands back a RUN of punctuation as one token (`);`, `)&&`, `||`); split it into operators,
# longest first, or the `;` in `$(seq 1 3); do` is swallowed and the loop after it goes unseen.
_PUNCT = frozenset("();<>|&")
_OPERATORS = (";;&", "&>>", "<<<", ";;", ";&", "&&", "||", "|&", "&>", ">>", ">&", ">|", "<<", "<&", "<>",
              ";", "(", ")", "|", "&", ">", "<")
_LOOP_HEADS = frozenset({"while", "until", "for", "select"})
# The shared heredoc stripper treats `sh` on the opener line as the shell INTERPRETER, so
# `cat > run.sh <<EOF` (a file being WRITTEN) keeps its body. Hide the suffix from it, then
# restore it: a pgrep pattern such as "close.sh --phase" must reach the parser unchanged.
_SCRIPT_SUFFIX_RE = re.compile(r"\.((?:ba|z|da|k)?sh)\b")
_MASKED_SUFFIX_RE = re.compile(r"\.Z((?:ba|z|da|k)?sh)\b")
# pgrep/pkill short options whose value is the rest of the cluster or the next word.
_VALUE_OPTS = frozenset("uUgGPstdFOr")
_VALUE_LONG_OPTS = frozenset({
    "uid", "euid", "pgroup", "group", "parent", "session", "terminal", "delimiter",
    "pidfile", "signal", "older", "newer", "runstates", "ns", "nslist", "cgroup",
})
_DEADLINE_RE = re.compile(r"\bdate\b[^;|&\n]*\+%[sN]|\bEPOCHREALTIME\b|\bSECONDS\b")
_COUNTER_OPS = frozenset({"-lt", "-le", "-gt", "-ge"})
_INPUT_BOUNDED = frozenset({"read", "getopts", "mapfile", "readarray"})


def _split_operators(tok):
    if not tok or any(ch not in _PUNCT for ch in tok):
        return [tok]
    out, i = [], 0
    while i < len(tok):
        for op in _OPERATORS:
            if tok.startswith(op, i):
                out.append(op)
                i += len(op)
                break
        else:
            out.append(tok[i])
            i += 1
    return out


def _tokenize(command):
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        lex.commenters = ""
        out = []
        prev_line = lex.lineno
        for tok in lex:
            out.extend(_split_operators(tok))
            if lex.lineno > prev_line:
                if (lex.lineno - prev_line) - tok.count("\n") > 0:
                    out.append(";")
                prev_line = lex.lineno
        return out
    except ValueError:
        return None


def _without_written_heredocs(command):
    masked = _SCRIPT_SUFFIX_RE.sub(r".Z\1", command)
    return _MASKED_SUFFIX_RE.sub(r".\1", _strip_heredoc_bodies(masked))


def _leading_keywords(cmd):
    """The control words that open a simple command: ``do until [ -f x ]`` opens with
    ``do`` then ``until``, ``then while pgrep ...`` with ``then`` then ``while``."""
    out = []
    for tok in cmd:
        if tok in _LEAD or tok in ("for", "select"):
            out.append(tok)
        else:
            break
    return out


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


def _basename(word):
    name = word.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name[:-4] if name.endswith(".exe") else name


def _command_word(cmd):
    """(command name, its argv) of a simple command, past control words, env
    assignments and the usual wrappers (``timeout 5 pgrep ...``)."""
    i, n = 0, len(cmd)
    while i < n:
        tok = cmd[i]
        if tok in _LEAD or _ENV_ASSIGN_RE.match(tok):
            i += 1
        elif tok in _WRAPPERS:
            i += 1
            while i < n and (cmd[i].startswith("-") or _DURATION_RE.match(cmd[i])
                             or _ENV_ASSIGN_RE.match(cmd[i])):
                i += 1
        else:
            return _basename(tok), cmd[i + 1:]
    return "", []


def _dash_c_script(argv):
    """The script string of ``bash -c '<script>'`` (also ``-lc``/``-ic``), else ''."""
    for i, a in enumerate(argv):
        if a.startswith("-") and not a.startswith("--") and a[1:].isalpha() and "c" in a[1:]:
            return argv[i + 1] if i + 1 < len(argv) else ""
    return ""


def _parse_pgrep_args(argv):
    """(full, exact, icase, pattern) from pgrep/pkill argv; pattern None when absent."""
    full = exact = icase = False
    pattern = None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--":
            pattern = argv[i + 1] if i + 1 < len(argv) else None
            break
        if a.startswith("--"):
            name = a[2:].split("=", 1)[0]
            if name == "full":
                full = True
            elif name == "exact":
                exact = True
            elif name == "ignore-case":
                icase = True
            elif name in _VALUE_LONG_OPTS and "=" not in a:
                i += 1
            i += 1
            continue
        if a.startswith("-") and len(a) > 1:
            letters = a[1:]
            if not letters.isdigit():
                for k, ch in enumerate(letters):
                    if ch == "f":
                        full = True
                    elif ch == "x":
                        exact = True
                    elif ch == "i":
                        icase = True
                    elif ch in _VALUE_OPTS:
                        if k == len(letters) - 1:
                            i += 1
                        break
            i += 1
            continue
        pattern = a
        break
    return full, exact, icase, pattern


def _self_matches(pattern, text, icase):
    """True when pgrep would match the shell that carries ``text`` in its argv."""
    if not pattern or len(pattern) > MAX_PATTERN_CHARS:
        return False
    try:
        return re.search(pattern, text, re.IGNORECASE if icase else 0) is not None
    except re.error:
        return (pattern.lower() in text.lower()) if icase else (pattern in text)


def _override_reason(tokens):
    for tok in tokens:
        if tok.startswith(OVERRIDE_TOKEN + "="):
            return tok.split("=", 1)[1].strip()
    return ""


def _find_violation(command, text, depth, in_loop):
    if not command or not isinstance(command, str) or len(command) > MAX_COMMAND_CHARS or depth > 2:
        return None
    text = command if text is None else text
    tokens = _tokenize(_without_written_heredocs(command))
    if not tokens:
        return None
    if depth == 0 and _override_reason(tokens):
        return None
    in_cond, in_for, nest = False, False, 0
    for raw in _simple_commands(tokens):
        cmd = _strip_redirects(raw)
        if not cmd:
            continue
        opens_for = False
        for word in _leading_keywords(cmd):  # in order: `do while ...` closes one header, opens the next
            if word in ("while", "until"):
                in_cond = True
            elif word == "do":
                in_cond, in_for, nest = False, False, nest + 1
            elif word == "done":
                nest = max(0, nest - 1)
            elif word in ("for", "select"):
                opens_for = True
        if opens_for:
            in_for = True  # until its `do`: a pgrep there is a word LIST, not a wait
            continue
        name, argv = _command_word(cmd)
        looping = in_loop or in_cond or nest > 0
        if name in _SHELLS:
            inner = _dash_c_script(argv)
            if inner:
                hit = _find_violation(inner, text, depth + 1, looping)
                if hit:
                    return hit
        elif looping and name in TOOLS and not in_for:
            full, exact, icase, pattern = _parse_pgrep_args(argv)
            if full and not exact and _self_matches(pattern, text, icase):
                return {"tool": name, "pattern": pattern, "guard": GUARD}
    return None


def find_violation(command):
    """Return a finding dict when ``command`` loops on a self-matching pgrep/pkill
    -f, else None. None means NO affirmative match (guard-2655), and every error
    path is None too, because a broken predicate must approve."""
    try:
        return _find_violation(command, None, 0, False)
    except Exception:
        return None


def _find_unbounded_wait(command):
    if not command or not isinstance(command, str) or len(command) > MAX_COMMAND_CHARS:
        return False
    stripped = _without_written_heredocs(command)
    if _DEADLINE_RE.search(stripped):
        return False
    tokens = _tokenize(stripped)
    if not tokens or any(t in _COUNTER_OPS for t in tokens):
        return False
    stack, head_kind = [], None
    for raw in _simple_commands(tokens):
        cmd = _strip_redirects(raw)
        if not cmd:
            continue
        is_head = False
        for word in _leading_keywords(cmd):
            if word in _LOOP_HEADS:
                is_head, head_kind = True, word
                if word in ("while", "until") and _command_word(cmd)[0] in _INPUT_BOUNDED:
                    head_kind = "bounded"
            elif word == "do":
                stack.append(head_kind)
            elif word == "done" and stack:
                stack.pop()
        if is_head:
            continue
        if any(k in ("while", "until") for k in stack) and _command_word(cmd)[0] == "sleep":
            return True
    return False


def find_unbounded_wait(command):
    """True when a while/until loop in ``command`` sleeps with no deadline derived
    from ``date +%s`` / ``$EPOCHREALTIME`` / ``$SECONDS`` and no counter test. A
    ``for`` loop, a ``read`` loop and a bare ``sleep`` are bounded by construction."""
    try:
        return _find_unbounded_wait(command)
    except Exception:
        return False


def deny_text(finding):
    tool = finding.get("tool", "pgrep")
    return (
        "BLOCKED by pgrep-pkill-wait-gate (" + finding.get("guard", GUARD) + "): a loop in this "
        "Bash call runs `" + tool + " -f " + repr(finding.get("pattern", "")) + "`, and that "
        "pattern matches the text of THIS command.\n\n"
        "MECHANISM: the shell that runs a Bash call carries the whole command text in its own "
        "command line, so `" + tool + " -f` finds that shell. `while pgrep -f X` then never ends, "
        "`until pgrep -f X` ends at once, and `pkill -f X` signals the shell running it. This "
        "wedged a pane for 26 h (goal g-115-3398); the knowledge-only guard-1238 did not prevent it.\n\n"
        "Use one of these instead:\n"
        "  1. Capture the PID at launch and poll it:\n"
        "       PID=$!; while kill -0 $PID 2>/dev/null; do sleep 1; done\n"
        "  2. Wait on a sentinel file the work writes when it finishes:\n"
        "       while [ ! -f /tmp/done ]; do sleep 1; done\n"
        "  3. Keep the literal out of the command text: the bracket idiom '[p]attern' works only "
        "when the unbracketed literal is spelled nowhere else in the same command.\n"
        "  4. Do not poll at all: background the work and end the turn; the harness re-invokes "
        "you when it completes.\n\n"
        "A genuine false positive (for example a pattern built at run time) clears with "
        + OVERRIDE_TOKEN + "=\"<why it cannot self-match>\" in the command. See guard-1238 and "
        "goal g-115-3398."
    )
