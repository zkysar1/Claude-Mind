"""Shared predicate: a variable assigned inside a backgrounded ``&&`` list and used after the ``&`` ().

The shape::

    S=dir && ( job_a > $S/a ) & ( job_b > $S/b ) & wait

guard-7490 records the hazard. A ``&`` backgrounds the WHOLE ``&&``/``||`` list in front
of it, assignment included, so the assignment runs in the asynchronous subshell and the
shell that expands the next command never sees it: ``> $S/b`` becomes ``> /b``, a stray
file at the filesystem root. The write and its read-back both go to the wrong path and
agree, so the check looks healthy until a parser opens the path it meant.

WHY A CHECK AT THE TOOL LAYER. guard-7490, guard-7714 and guard-7546 were all active when
the shape recurred, on four agents (bravo, echo, zeta, alpha) between 2026-09-27 and
2026-10-26, and guard-7490 read retrieval_count 16 with times_helpful 0 on 2026-10-26.
Composing a Bash command is not a retrieval decision point (guard-2308), so a rule that
is only retrievable never reaches the moment it governs. The hook reads the command text
and does not need the realization the rule exists to supply.

PARSES, DOES NOT GREP (rb-9842). The command is tokenized with shlex after a quote-aware
pass (comments blanked, a ``$`` inside single quotes made literal, a quoted ``'&'`` made
a plain word), so a quoted message, a comment or a heredoc note that merely DESCRIBES the
shape is never an operator or a reference. The scan then reads the command as a sequence
of AND-OR lists:

* a pure-assignment command (``NAME=value``, ``export NAME=value``, ``declare ...``)
  inside a list records NAME against that list;
* a list ended by ``;`` or a newline is foreground: its names are set in the shell that
  reads the rest of the command, and a name assigned there is never reported;
* a list ended by a lone ``&`` is asynchronous: its names are LOST, and any later
  ``$NAME`` / ``${NAME...}`` word is the finding;
* a reference inside the same list as the assignment is fine (the async subshell has it),
  and so is one after a later foreground re-assignment of the same name.

SCOPE, stated so a miss is not mistaken for coverage. Covered: the shape above at the
top level of a command, including ``cd X && S=... && source f && ( job ) &`` and an
assignment on a continuation line. Parentheses and brace groups are read OPAQUELY: a
reference inside one is checked, but an assignment or ``&`` inside one is not analysed,
so ``S=dir && { ( a ) & ( b > $S/x ) & wait; }`` (correct) is not flagged and
``( S=dir && ( a ) & ( b > $S/x ) & )`` (broken) is not either. NOT covered: ``read`` /
``for`` / ``printf -v`` assignments, a variable assigned in an EARLIER Bash call (each
call is a fresh shell; guard-7546 covers that in prose), ``eval`` / ``bash -c`` bodies
(one quoted token here), and whatever follows a ``case`` pattern (its bare ``)`` ends the
analysis at that point; a shape before it is still found). It is a tripwire for the
measured shape, not a shell interpreter.

A name already assigned by an EARLIER foreground list is never reported, even if the
backgrounded list assigns it again: the parent then holds a value, so the later word
resolves to a stale path rather than to ``/``.

MEASURED against recorded traffic (2026-10-26, kernel 6.8.0-142-generic): the 6
transcripts under this box's Claude project directory (438 MB, 2026-10-07 to 2026-10-26),
12,675 Bash tool calls, iterated with bash-hook-corpus-replay.py's own iter_bash_commands.
50 passed the cheap prefilter, 0 were unparseable, 0 raised, and 2 were flagged (0.016% of
calls). Both were read and both are the shape: one redirects three later groups through
an unset scratch path, one reads a result with ``ls`` after a backgrounded ``P=... && ... &``.
False positives: 0 of 12,675 calls (rule of three: under 0.024% at 95% confidence). Both
flags re-run through the production wrapper agreed. A looser textual detector found 18
further candidates this predicate approved; each was read. 17 approvals are right (an
assignment ended by ``;``, a ``&`` inside quotes, a URL or a parenthesised group, a name
re-assigned in the foreground, and this work's own test text) and 1 is the documented
``bash -c`` gap: the shape live inside a single-quoted ``bash -c`` body, one token here.
Read it as a bound on noise, not as recall: the corpus is one box and one agent, so recall
rests on the two genuine hits plus the recorded incident shapes pinned in
test_backgrounded_assignment_gate.py.
Known miss, measured: a double-quoted string whose ``$(...)`` holds a quote of the other
kind (``"$(echo '"')"``) unbalances the quote-aware pass; the text is then left as
written, shlex declines it, and the gate stays silent on that command. Advisory only, so
no deny escalation follows from this measurement.
"""

import re

try:
    # A heredoc body is DATA, not a command: notes written via `cat > f <<EOF` that
    # describe the shape must not fire. One implementation, shared by the sibling
    # predicates; an interpreter-fed body is kept.
    from _embedded_block_predicate import _strip_heredoc_bodies
except Exception:  # pragma: no cover - fail open, never break the hook
    def _strip_heredoc_bodies(text):
        return text

try:
    # shlex with punctuation_chars, newlines turned into `;`: the shared command
    # tokenizer. It leaves runs of operator characters glued (`)&(`), split below.
    from _leading_wildcard_grep_predicate import _tokenize
except Exception:  # pragma: no cover - fail open
    _tokenize = None

GUARD = "guard-7490"

# Stands in for a `$` that single quotes made literal, so the reference scan skips it.
_LITERAL_DOLLAR = chr(0xE000)

_ASSIGN_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\+?=")
_BARE_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_REF_RE = re.compile(r"\$(?:\{[!#]?([A-Za-z_][A-Za-z0-9_]*)|([A-Za-z_][A-Za-z0-9_]*))")
_DECL_WORDS = frozenset({"export", "readonly", "declare", "typeset", "local"})
# Words that may sit in front of an assignment without making it another command.
_LEAD_WORDS = frozenset({"!", "if", "then", "elif", "else", "while", "until", "do", "time"})
_REDIRECTS = frozenset({">", ">>", "<", "<<", "<<<", "<<-", ">&", "<&", "&>", "&>>", ">|"})
# A newline after one of these continues the list instead of ending it.
_CONTINUES = frozenset({"&&", "||", "|", "|&"})
_PUNCT = frozenset("();<>|&")
_OPERATOR_RE = re.compile(r";;&|<<<|<<-|&>>|&&|\|\||\|&|&>|>>|>&|<&|>\||<<|;;|;&|[;&|()<>]")
# A lone `&` (not `&&`, `2>&1`, `&>`, `|&`) and an assignment word: the two things a
# finding needs. Both are linear scans, so the common command costs two regex passes.
_LONE_AMP_RE = re.compile(r"(?<![&>|<])&(?![&>])")
_ASSIGN_WORD_RE = re.compile(r"(?:^|[\s;&|(])(?:export\s+|declare\s+(?:-\w+\s+)*|local\s+|readonly\s+)?[A-Za-z_][A-Za-z0-9_]*\+?=")


def _is_operators(body):
    return all(ch in _PUNCT for ch in body)


def _sanitize(text):
    """Show a tokenizer that forgets quoting what the quoting meant.

    shlex drops quote characters, so afterwards a single-quoted ``'$S'`` reads as an
    expansion, a quoted ``'&'`` reads as the background operator, and the words of a
    comment read as code. This returns the text with comments blanked, the ``$`` inside
    single quotes swapped for a sentinel, and a quoted string made only of operator
    characters swapped for a plain word. Unbalanced quoting returns the text unchanged,
    which the tokenizer then declines.
    """
    out = []
    i, n = 0, len(text)
    prev = ""
    while i < n:
        c = text[i]
        if c == "\\" and i + 1 < n:
            out.append(text[i:i + 2])
            prev = text[i + 1]
            i += 2
        elif c == "'":
            j = text.find("'", i + 1)
            if j < 0:
                return text
            body = text[i + 1:j]
            out.append("_Q" if body and _is_operators(body) else "'" + body.replace("$", _LITERAL_DOLLAR) + "'")
            prev = "'"
            i = j + 1
        elif c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            if j >= n:
                return text
            body = text[i + 1:j]
            out.append("_Q" if body and _is_operators(body) else text[i:j + 1])
            prev = '"'
            i = j + 1
        elif c == "#" and (not prev or prev in " \t\n;&|()<>"):
            j = text.find("\n", i)
            if j < 0:
                break
            i = j
        else:
            out.append(c)
            prev = c
            i += 1
    return "".join(out)


def _tokens(command):
    """Tokens with every shell operator standalone, or None when unparseable."""
    if _tokenize is None:
        return None
    raw = _tokenize(_sanitize(_strip_heredoc_bodies(command)))
    if raw is None:
        return None
    out = []
    for tok in raw:
        if len(tok) > 1 and all(c in _PUNCT for c in tok):
            out.extend(_OPERATOR_RE.findall(tok))
        else:
            out.append(tok)
    return out


def _assignments(words):
    """``{NAME: word}`` when ``words`` is an assignment-only simple command, else {}."""
    i = 0
    while i < len(words) and words[i] in _LEAD_WORDS:
        i += 1
    decl = i < len(words) and words[i] in _DECL_WORDS
    if decl:
        i += 1
        while i < len(words) and words[i].startswith("-"):
            i += 1
    rest = words[i:]
    found = {}
    for word in rest:
        match = _ASSIGN_RE.match(word)
        if match:
            found[match.group(1)] = word
        elif not (decl and _BARE_NAME_RE.match(word)):
            return {}
    return found


def _reference(tok, lost, in_list):
    """A finding when ``tok`` expands a name lost to a backgrounded list, else None."""
    if "$" not in tok or not lost:
        return None
    for match in _REF_RE.finditer(tok):
        name = match.group(1) or match.group(2)
        if name in lost and name not in in_list:
            return {"name": name, "assignment": lost[name].replace(_LITERAL_DOLLAR, "$"),
                    "reference": tok.replace(_LITERAL_DOLLAR, "$"), "guard": GUARD}
    return None


def _scan(tokens):
    nest = brace = 0       # ( ) and { } groups, read opaquely
    words = []             # words of the simple command being read (group bodies excluded)
    piped = False          # the command is a pipeline stage: its assignments are subshell-local
    redirect = False       # the next word is a redirect target, not a command word
    in_list = {}           # NAME -> word, assigned in the AND-OR list being read
    fg = set()             # names a finished foreground list assigned
    lost = {}              # NAME -> word, assigned in a list that ended in `&`
    prev = None

    def end_command():
        nonlocal words
        if not piped:
            in_list.update(_assignments(words))
        words = []

    def end_list(background):
        nonlocal in_list, piped
        end_command()
        for name, word in in_list.items():
            if background:
                if name not in fg:
                    lost[name] = word
            else:
                fg.add(name)
                lost.pop(name, None)
        in_list = {}
        piped = False

    for tok in tokens:
        before, prev = prev, tok
        if tok == "(":
            nest += 1
            redirect = False
            continue
        if tok == ")":
            nest -= 1
            if nest < 0:
                return None  # a case pattern or a stray paren: not a shape this reads
            continue
        command_start = all(w in _LEAD_WORDS for w in words)
        if not nest and tok == "{" and command_start:
            brace += 1
            continue
        if not nest and tok == "}" and brace and command_start:
            brace -= 1
            continue
        if nest or brace:
            hit = _reference(tok, lost, in_list)
            if hit:
                return hit
            continue
        if tok in (";", ";;", ";&", ";;&"):
            if tok == ";" and before in _CONTINUES:
                prev = before
                continue
            end_list(False)
        elif tok == "&":
            end_list(True)
        elif tok in ("&&", "||"):
            end_command()
            piped = False
        elif tok in ("|", "|&"):
            words = []
            piped = True
        elif tok in _REDIRECTS:
            if words and words[-1].isdigit():
                words.pop()
            redirect = True
        else:
            hit = _reference(tok, lost, in_list)
            if hit:
                return hit
            if redirect:
                redirect = False
            else:
                words.append(tok)
    return None


def find_violation(command):
    """Return a finding dict when ``command`` is the flagged shape, else None.

    None means NO affirmative match: callers say nothing (guard-2655). Every error
    path is also None, because a broken predicate must approve.
    """
    if not command or not isinstance(command, str):
        return None
    # Cheap exit on the overwhelming majority of Bash calls: a finding needs a lone
    # `&`, a `$` reference and an assignment word somewhere in the command.
    if "$" not in command or not _LONE_AMP_RE.search(command) or not _ASSIGN_WORD_RE.search(command):
        return None
    tokens = _tokens(command)
    if not tokens:
        return None
    return _scan(tokens)


def advisory_text(finding):
    """What was seen, the mechanism, and guard-7490's DO.

    CONCATENATED, NOT .format()/%-formatted (guard-3803): the example carries literal
    braces (`${S:?}`), a formatter raises on them, and the gate's fail-open would turn
    the advisory into silence with nothing reporting an error.
    """
    name = finding["name"]
    return (
        "ADVISORY from backgrounded-assignment-gate (" + finding["guard"] + "): `"
        + name + "` is assigned inside an && list that ends in `&` (`"
        + finding["assignment"][:60] + "`) and then used after that `&` (`"
        + finding["reference"][:60] + "`). The command still runs.\n\n"
        "MECHANISM: `&` backgrounds the WHOLE list in front of it, assignment included, "
        "so the assignment runs in the async subshell and the shell that expands the "
        "later word never sees it. `> $" + name + "/out` becomes `> /out`, a stray file "
        "at the filesystem root, and a read-back of the same wrong path agrees with the "
        "write, so the check looks healthy.\n\n"
        "DO: set the variable in its own statement BEFORE any `&`, and write every "
        "redirect or file argument that uses it as \"${" + name + ":?}\" so an unset "
        "variable aborts loudly instead of resolving to /:\n"
        "    " + name + "=<dir>; ( job_a > \"${" + name + ":?}/a\" ) & "
        "( job_b > \"${" + name + ":?}/b\" ) & wait\n"
        "Same precedence rule as guard-7340. See " + finding["guard"] + "."
    )
