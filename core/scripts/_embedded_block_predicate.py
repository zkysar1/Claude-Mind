#!/usr/bin/env python3
"""Detect the hand-rolled embedded-block-extraction shape. SSOT for two consumers.

WHY THIS EXISTS (g-115-6228, closing guard-2222 at the TOOL layer).

guard-2222 says: do not hand-roll `grep -n` for an opening marker plus
`awk`/`sed` line arithmetic to pull an embedded code block out of a host file --
use core/scripts/extract-embedded-block.sh. The rule is correct, retrievable and
heavily retrieved (times_active 1796, retrieval_count 69) and it STILL did not
reach the moment of use three times, across three different agents, in 13 days:

  foxtrot 2026-08-01 (g-005-31)   grep -n opener + awk closer + sed slice
  bravo   2026-08-09 (g-335-1035) sed slice on bounds from a pre-edit read
  echo    2026-08-14 (g-326-220)  grep -nF opener + awk closer + sed slice

The rule's own text pre-commits the escalation: "Treat a further recurrence as
evidence for closing this at the TOOL layer (make the hand-rolled path harder or
the helper the obvious default), not for restating the rule again." This module
is that closure. It is deliberately NOT a fourth prose restatement.

WHY THE SHAPE IS THE RIGHT THING TO MATCH. All three incidents share one
invariant: a line number is obtained for a file, and then that file is sliced by
line number. The failure is never loud -- a wrong byte range yields output that
reads exactly like a fact about the file (a false apostrophe violation, a false
IndentationError, a false SyntaxError naming an innocent script). So the trigger
must be the OPERATION, not any particular error.

THREE FORMS, because requiring both halves in one command would miss bravo's:

  A. DERIVE+SLICE -- TWO line numbers are derived into variables
     (start=$(grep -n ...), end=$(awk '... {print NR; exit}' ...)) AND a slice
     has a COMPUTED bound (sed -n "${a},${b}p", sed -n "$((s+1)),$((e-1))p",
     awk NR>=s, head -n "$e" | tail -n +"$s") in the same command. Catches
     foxtrot and echo: a block has two ends, and each has to be found. Nothing
     checks that the variables are the ones in the range. A WINDOW (below) is
     not a computed bound.
  B. SLICE+INTERPRET -- a line-range slice handed to an interpreter or syntax
     check as its PROGRAM, through its own pipeline (| python3, | bash,
     | bash -n, a -c that parses stdin) or as a substitution standing where the
     program goes (bash -n <(sed ...), eval "$(sed ...)"). Catches bravo, whose
     bounds came from an EARLIER read so no grep -n appears in the command at
     all. This is the form that manufactures the most convincing false
     evidence, because the interpreter's complaint names a real file and a real
     line.
  C. The same through a file: a sed or head|tail slice written to a file that a
     later step of the same command runs, checks or reads its program from
     (sed -n '10,40p' h.sh > b.py; python3 -m py_compile b.py; bash -s < b.sh).
     Reported as form B.

WHAT IS NOT THE SHAPE (g-306-795, measured 2026-12-19). Printing a slice with
literal bounds is reading, whatever else the command holds. Until that date
form A took any slice beside any `grep -n`, and form B any slice in a command
that named an interpreter anywhere. Replayed over 50,467 real Bash commands (8
sessions, one box), that predicate fired 268 times and no firing was a block
pulled out to run or check: 250 of form A printed a literal range beside a
`grep -n` that fed it nothing, the 17 of form B printed a range beside a check
of the WHOLE file (`bash -n host.sh; sed -n '1,30p' host.sh`) or piped it
through a filter script, and one read a section from a line number it had
derived. A literal bound cannot be a line number derived in the same command,
so form A now needs a variable in the range, and form B needs the slice to be
the interpreter's program.

ONE found line is not a block either. Every command in the replay that derived
a line and sliced by it (8 of 8, the one above among them) derived ONE line
number and showed a fixed number of lines around it: sed -n "$n,$((n+40))p",
awk -v s="$n" 'NR>=s && NR<s+60'. That is how a section under a heading is
read. Both incidents derived TWO, an opener and a closer. So form A needs two
variables that each take a line number, and a WINDOW, a range whose two ends
are one name give or take constants ("${n},+5p", head -n "$n" | tail -n 12),
is not a computed bound even then. The window test alone was not enough: the
day it was installed it fired on awk -v a="$((n-6))" -v b="$((n+22))"
'NR>=a && NR<=b', one found line behind two names. The replay now fires on
none and the three incidents are the positive controls.

The reviews of that change (same day) found shapes it had dropped or had never
read, and they are read now: an arithmetic, last-line or /regex/ bound in a sed
range, a quote that closes before the p ("$s,$e"p), sed's -n and head's count
in any spelling (-En, --quiet, head -40), an NR test after a && of awk's own
program, rg -n, a plain shell as the pipe's reader, a pipe that ends its line,
a # comment, the substitution forms of B, a { ...; } group piped as a whole,
the string that bash -c, eval or ssh (or a wrapper named for it) runs, and form
C, by path and on stdin. NOT READ, each a miss and never a false report:
  - sed 'A,B!d', awk's own /A/,/B/ range, NR on the right (10<=NR), tail -n +N
    piped into head, gawk or mawk, and a bound that is a command substitution;
  - a line number taken any other way than NAME=$(...) around grep -n, rg -n
    or awk's print NR (read, a for loop, sed =, nl, cat -n), and one found line
    with a derived length;
  - a reader other than python, bash, sh or zsh (dash, node, perl), a word in
    front of it other than env, sudo, time or nice (timeout 5, nohup, exec) or
    an option of one that takes a value (sudo -u x), and a slice piped into
    ssh, a loop, a ( ) subshell or xargs;
  - form C through tee, through a path spelled two ways ($PWD/b.sh, b.sh), from
    an awk slice, checked by anything but the interpreters themselves
    (shellcheck, ast.parse of the file), or run by a LATER command.
Form A reads the text as written, so two derivations and a computed slice
spelled out inside quotes or a comment are reported; only heredoc bodies are
stripped.

LINEAR IN THE TEXT. The patterns are applied one simple command at a time (see
_SIMPLE below), never as one regex that scans on from every command word to the
end of its line: that form took 11 s on one 5,000-character line. For the same
reason form C finds where a pipeline writes once, not once for each of its
slices (14 s on one pipeline of 10,000 ranges).

SKIP, NEVER SWALLOW (guard-2655). On anything short of an affirmative match this
returns None. A structural scanner that runs forward on a partial match emits a
line-numbered accusation against a CORRECT file, which is worse than a miss: the
blamed author has nothing to fix and the cost repeats on every box, every run.
Both consumers are report-only for the same reason.

Pure and side-effect free: no I/O, standard-library text helpers only, so both consumers and
the tests exercise identical logic. Mirrors _swakeup_predicate.py, which is the
framework's existing gate+detective SSOT precedent.
"""

import bisect
import itertools
import os
import re
import shlex

HELPER = "core/scripts/extract-embedded-block.sh"
SKILL = "/extract-and-run-embedded-block"

# Already doing the right thing -- never advise against the helper itself.
_USES_HELPER = re.compile(r"extract[-_]embedded[-_]block")

# --- how the patterns below read a command ------------------------------------
# One SIMPLE COMMAND at a time: a run with no |, ;, & or newline, quotes not
# considered, so an escaped pipe inside a grep pattern ends a run too, which can
# only lose a match. Each test is "the first WORD of the run, then the first X
# after it", one search each, and the work is linear in the text. The single
# regexes these replaced, of the form \bsed\b[^|;&\n]*-n[^|;&\n]*?RANGE, tried
# every sed against every -n after it and every range after that: 11 s on one
# 5,000-character line of "sed -n ", cubic (review of , 2026-12-19).
_SIMPLE = re.compile(r"[^|;&\n]+")
# Every slice alternative opens on one of these command words.
_SLICE_WORDS = ("sed", "awk", "head")
_WORD = {w: re.compile(r"\b%s\b" % w) for w in _SLICE_WORDS + ("grep", "rg", "tail")}

# --- half 1: a line NUMBER is derived from a file -----------------------------
# grep -n / -nF / -Fn / --line-number, and rg -n  (short flags may be bundled)
_GREP_NUMBERS = re.compile(r"\s-\w*n\w*|\s--line-number")
# awk '/pat/{print NR}'  -- asking awk which line matched
_PRINT_NR = re.compile(r"\bprint\s+NR\b")

# --- half 2: a file is SLICED by line range -----------------------------------
# An EXPANSION is how a script carries a computed bound: $a, ${a}, $((a+4)). The
# braced form is spelled out rather than a loose [\w\}]+ class: `${start}`
# opens with a brace, and a character class that accepts `}` but not `{`
# silently fails to match the single most common way a script carries computed
# bounds. Caught by this module's own positive control on first run
# () -- the earlier tests passed only because their slice half was
# matching the awk alternative instead.
_EXPANSION = r"\$(?:\{[^{}\n]*\}|\(\([^()\n]*\)\)|[A-Za-z_]\w*)"
# sed -n '12,40p'  /  sed -n "$a,$b p"  /  sed -n "${a},$((a+4))p"  /  '12,$p'
# A range starts on a number, an expansion or a /regex/ address. It may also
# end on +N (that many lines on) or on $ (the last line). Quotes may close
# around the comma or before the p ("$s","$e"p), and the p may sit in braces
# ('3,9{p;}').
_REGEX_ADDRESS = r"/(?:[^/\\\n]|\\.)*/"
_SED_PRINT_RANGE = re.compile(
    r"((?P<first>(?<!\d)\d+|" + _EXPANSION + "|" + _REGEX_ADDRESS + r")[\s\"']*,[\s\"']*"
    r"(?P<last>" + _EXPANSION + r"|\+?\d+|\\?\$|" + _REGEX_ADDRESS + r"))[\"']*\s*\{?\s*p")
# sed's -n in any spelling (-n, -ne, -En, --quiet, --silent), and head's count
# in any spelling (-n 40, -40, -$e, --lines=40).
_SED_QUIET = re.compile(r"\s-[A-Za-z]*n|\s--(?:quiet|silent)\b")
_HEAD_COUNT = re.compile(r"\s-(?:n|[\"']?[\d$]|-lines\b)")
_IS_EXPANSION = re.compile(r"\$[{(A-Za-z_]")
_NAME = re.compile(r"(?<!\w)[A-Za-z_]\w*")  # 0x28 is a number, not the name x28
# awk 'NR>=12 && NR<=40'
_NR_TEST = re.compile(r"\bNR\s*(?:>=|>|==)")

# What makes a bound COMPUTED where no range is captured: awk's NR held against
# a name (never `NR==FNR`, the two-file idiom) or against a shell variable
# spliced in after a closing quote ('NR>='$n), and a tail count that is a
# variable.
_NR_AGAINST = re.compile(r"\bNR\s*(?:>=|<=|>|<|==)\s*[\"']*\s*\$?[({]*(?!FNR\b)([A-Za-z_]\w*)")
_COUNT_IS_VARIABLE = re.compile(r"-(?:n[ \t]*|-lines=)?[\"']?\+?[\"']?\$")
# An awk program holds && and ; of its own, so the computed test reads on past
# the simple command, to the next pipe or newline, and no further than this.
_AWK_PROGRAM_END = re.compile(r"[|\n]")
_AWK_PROGRAM_MAX = 400

# Every form needs a slice, and every slice alternative opens on one of
# _SLICE_WORDS, so a text that holds none of them as a whole word cannot match.
# detect() asks this first. The corpus audit calls detect() once per line of the
# repo, and sending every one of those windows through the heredoc strip, the
# pipeline scan and the patterns took the audit's own test 449 s on a Windows
# desktop, against the suite's limit of 600 s per test ().
# test_embedded_block_predicate.py holds one planted positive per word.
_SLICE_COMMAND_WORD = re.compile(r"\b(?:%s)\b" % "|".join(_SLICE_WORDS))

# --- form B: the slice is the PROGRAM of an interpreter or syntax check --------
# Cheap first questions. Is there a pipe into one of these words at all ...
# (the reader may open the next line: a pipe can end its own, with a backslash or without)
_PIPED_INTERPRETER = re.compile(r"\|&?(?:[ \t]*\\?\r?\n)*[^|\n]*\b(?:python3?|py|bash|sh|zsh)\b")
# ... or a substitution that opens on a slice: bash -n <(sed ...), eval "$(sed ...)".
_SUBSTITUTED_SLICE = re.compile(
    r"(?:<\(|\$\(|" + chr(96) + r")\s*(?=(?:%s)\b)" % "|".join(_SLICE_WORDS))
_SHELLS = ("bash", "sh", "zsh")
_PYTHON = re.compile(r"^(?:python3?(?:\.\d+)?|py)(?:\.exe)?$")
# Commands whose operands are program text.
_RUNS_ITS_OPERAND = ("eval", "source", ".")
# A word in front of a command that changes how it runs, not what runs.
_BEFORE_THE_COMMAND = ("env", "sudo", "time", "nice", "if", "elif", "while", "until", "then", "else", "do", "!")
# Python options that name no program: `py -3`, `python3 -I -u`. -W and -X take a value.
_NO_PROGRAM_FLAG = re.compile(r"^-[3BEIOPRSbdqsuv]+$")
_FLAG_WITH_VALUE = ("-W", "-X")
_STDIN_OPERANDS = ("-", "/dev/stdin")
# A `-c` program that parses, compiles or runs what it reads from the pipe: one
# line that holds both the call and the read.
_PARSER_CALL = re.compile(r"(?:\bast\.parse|(?<![.\w])compile|(?<![.\w])exec)\(")
_STDIN_READ = re.compile(r"\bstdin\b|\bopen\(\s*0\s*[,)]")
# --- form C: where a slice is written, and what can run that file later --------
# > and 1> write the slice; 2> and &> are left out.
_WRITTEN_TO = re.compile(r"(?<![02-9&>])>>?\s*(?!&)([^\s|;&<>()]+)")
# < x hands a reader its program: bash -s < b.sh, python3 < b.py.
_READ_FROM = re.compile(r"(?<![<\d])<(?![<(&])\s*([^\s|;&<>()]+)")
# A word that can run a file: an interpreter, source, ./x, /x or . x
_RUNNER_WORD = re.compile(r"\b(?:python3?|py|bash|sh|zsh|source)\b|\./|(?<![^\s;&|(])(?:/|\.\s)")
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_REDIRECTION = re.compile(r"^\d*(?:>>?|<)")
_BARE_REDIRECTION = re.compile(r"^\d*(?:>>?|<)$")
# One harness hands the gate every command as `bash -c '<script>'`, with the
# pipeline inside one quoted word. eval runs its words, and ssh, or a wrapper
# named for it (remote-ssh.sh), runs its command on the far side.
_RUNS_A_STRING = re.compile(r"\b(?:bash|sh|zsh)[ \t]+-[a-z]*c\b|\beval\b|ssh\b")
_DASH_C_FLAG = re.compile(r"^-[a-z]*c$")
_SSH = re.compile(r"(?:^|[-_.])ssh(?:\.sh)?$")
_OPERATOR = re.compile(r"[;&|()<>]+")
_SCRIPT_DEPTH = 3


# A heredoc BODY is data being written, not commands being executed. Measured
# live (, first substantive firing after wiring): the gate fired on a
# `cat > record.md <<EOF` whose PROSE described the hand-rolled shape -- an
# experience record about this very defect. Documentation, guardrail text and
# commit messages all discuss the shape by quoting it, so without this the gate
# accuses every document that explains it, and an advisory that cries wolf is
# ignored inside a day (guard-2222 already carries times_noise 9).
#
# This is the gate-side counterpart of the prose filtering guard-319 mandates
# for corpus scanners; the detective got _prose_filter and the gate originally
# got nothing.
#
# EXCEPTION: a heredoc fed to an INTERPRETER is executed, so its body is real.
# `bash <<EOF` / `python3 - <<EOF` keep their bodies.
#
# DIRECTION OF ERROR, chosen deliberately: when an opener has no closing
# delimiter, strip to END rather than stripping nothing. guard-2655 says a
# scanner must SKIP rather than SWALLOW, but that rule governs ACCUSING -- here
# the swallow direction produces FEWER accusations. For an advisory a false
# negative is a missed reminder; a false positive is noise that retires the
# whole gate. Strip generously.
_HEREDOC_OPEN = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")
# SHELL only. A `python3 - <<EOF` body is PYTHON, where a shell-shaped string is
# a literal, not an execution -- the same distinction the detective draws for .py
# files. Keeping python bodies made the gate fire on its own test harness.
_HEREDOC_SHELL = re.compile(r"\b(?:bash|sh)\b")
_HEREDOC_AFTER_SHELL = re.compile(r"<<-?\s*['\"]?[A-Za-z_]")


def _heredoc_to_interpreter(line):
    """A shell word with a heredoc opener after it on the same line: the first
    such word, then the first opener after it, so a long line costs one pass."""
    word = _HEREDOC_SHELL.search(line)
    return bool(word and _HEREDOC_AFTER_SHELL.search(line, word.end()))


def _strip_heredoc_bodies(text):
    """Remove heredoc bodies that are WRITTEN rather than EXECUTED."""
    lines = text.split("\n")
    out = []
    i = 0
    while i < len(lines):
        line = lines[i]
        out.append(line)
        m = _HEREDOC_OPEN.search(line)
        if not m:
            i += 1
            continue
        if _heredoc_to_interpreter(line):
            i += 1          # executed body -- keep it verbatim
            continue
        delim = m.group(2)
        i += 1
        while i < len(lines) and lines[i].strip() != delim:
            i += 1          # drop the body
        if i < len(lines):
            out.append(lines[i])   # keep the closing delimiter line
            i += 1
    return "\n".join(out)


# `grep -n PAT host.py | sed -n '1,40p'` pages grep's own MATCH LINES and cuts
# no byte range of any file. It was exempt by name from 2026-11-24 (94 of ~575
# advisories in 72 h on 11 worker Bodies, and one Body, , then called
# the helper 376 times on a Python file). A page has literal bounds, so the
# computed-bound rule above now covers it and the exemption is gone.


def _pipeline_stages(text):
    """Yield each pipeline as a list of (start, end) stage spans, split on the
    UNQUOTED `|` (pipe) and on unquoted `;`, `&`, `||`, newline (pipeline ends).

    A real quote-state scan (single quotes literal, double quotes honour `\\`,
    a bare `\\` escapes one character) -- never quote-count parity (guard-1989).
    A `\\|` inside a grep pattern is therefore never read as a pipe. `|&` is a
    pipe, and a newline after a trailing pipe does not end the pipeline. A `#`
    that opens a word starts a comment, passed over to the end of its line: an
    apostrophe in one opened a quote that hid every line after it."""
    pipelines, stages = [], []
    start = i = 0
    quote = None
    empty = True  # the stage in hand holds nothing but white space so far
    n = len(text)
    while i < n:
        c = text[i]
        if quote is None and c == "#" and (i == 0 or text[i - 1] in " \t\r\n;|&("):
            nl = text.find("\n", i)
            i = n if nl == -1 else nl  # the newline is read next
            continue
        if empty and not c.isspace():
            empty = False
        if quote == "'":
            if c == "'":
                quote = None
        elif quote == '"':
            if c == "\\":
                i += 1
            elif c == '"':
                quote = None
        elif c == "\\":
            i += 1
        elif c in "'\"":
            quote = c
        elif c == "|" and text[i + 1:i + 2] != "|":
            stages.append((start, i))
            i += 1 if text[i + 1:i + 2] == "&" else 0  # |& pipes stderr as well
            start = i + 1
            empty = True
        elif c == "&" and (text[i - 1:i] in ("<", ">") or text[i + 1:i + 2] == ">"):
            pass  # a redirection (2>&1, &>f), not a command separator
        elif c in "\r\n" and stages and empty:
            pass  # a pipeline goes on after a trailing pipe
        elif c in ";&\n" or (c == "|" and text[i + 1:i + 2] == "|"):
            stages.append((start, i))
            pipelines.append(stages)
            stages = []
            i += 1 if c == "|" or text[i + 1:i + 2] == "&" else 0
            start = i + 1
            empty = True
        i += 1
    stages.append((start, n))
    pipelines.append(stages)
    return pipelines


# NAME=$( or NAME=` still open where a line-number source begins: the variable
# that takes the line number. Nothing closes or nests in between, and both are
# on one line.
_TAKES_THE_LINE = re.compile(
    r"(?<![\w$])([A-Za-z_]\w*)=[\"']?(?:\$\(|" + chr(96) + r")[^()" + chr(96) + r"\n]*$")
_LOOK_BACK = 200


def _derived_lines(text):
    """(the first line-number source as written, the variables a line number is
    assigned to). A source is grep -n, rg -n or awk ... print NR; the variable is the
    NAME of a NAME=$( still open where the source begins."""
    first, takers = None, set()
    for run in _SIMPLE.finditer(text):
        s, e = run.span()
        for word, asks in (("grep", _GREP_NUMBERS), ("rg", _GREP_NUMBERS), ("awk", _PRINT_NR)):
            w = _WORD[word].search(text, s, e)
            if not w:
                continue
            stop = e
            if word == "awk":  # its program holds && and ; of its own
                limit = min(len(text), w.start() + _AWK_PROGRAM_MAX)
                cut = _AWK_PROGRAM_END.search(text, w.end(), limit)
                stop = cut.start() if cut else limit
            m = asks.search(text, w.end(), stop)
            if not m:
                continue
            first = first or text[w.start():m.end()].strip()
            taker = _TAKES_THE_LINE.search(text, max(0, w.start() - _LOOK_BACK), w.start())
            if taker:
                takers.add(taker.group(1))
    return first, takers


def _window(first, last):
    """True when the two ends of a range are ONE derived line give or take
    constants ($n and $((n+40)), ${n} and +5): a fixed number of lines around a
    line that was found, which is how a section is read and not how a block is
    bounded."""
    names = set(_NAME.findall(first))
    return bool(names) and (last[:1] == "+" or names == set(_NAME.findall(last)))


def _slices(text, start=0, stop=None):
    """Every line-range slice that begins in text[start:stop], as (begin, end,
    computed, word): a sed print range under -n, awk's NR held against a bound,
    head -n piped into tail. computed says a bound is an expansion or a name; a
    literal cannot be a line number derived in the same command, and a window
    (_window) is a section being read."""
    stop = len(text) if stop is None else stop
    for run in _SIMPLE.finditer(text, start, stop):
        s, e = run.span()
        word = _WORD["sed"].search(text, s, e)
        flag = word and _SED_QUIET.search(text, word.end(), e)
        if flag:
            for r in _SED_PRINT_RANGE.finditer(text, flag.end(), e):
                computed = _IS_EXPANSION.search(r.group(1)) and not _window(r.group("first"), r.group("last"))
                yield word.start(), r.end(), bool(computed), "sed"
        word = _WORD["awk"].search(text, s, e)
        if word:  # the program holds && of its own: NR<=e && NR>=s
            limit = min(len(text), word.start() + _AWK_PROGRAM_MAX)
            cut = _AWK_PROGRAM_END.search(text, word.end(), limit)
            program_end = cut.start() if cut else limit
            test = _NR_TEST.search(text, word.end(), program_end)
            if test:
                names = _NR_AGAINST.findall(text, word.start(), program_end)
                # NR>=s && NR<s+60 holds NR against one name twice: a window
                computed = names and not (len(names) > 1 and len(set(names)) == 1)
                yield word.start(), test.end(), bool(computed), "awk"
        word = _WORD["head"].search(text, s, e)
        if word and _HEAD_COUNT.search(text, word.end(), e) and text[e:e + 1] == "|":
            after = _SIMPLE.match(text, e + 1)
            tail = after and _WORD["tail"].search(text, after.start(), after.end())
            if tail:
                # head -n "$n" | tail -n 12 is a window: only the tail's count bounds a block
                computed = _COUNT_IS_VARIABLE.search(text, tail.end(), after.end())
                yield word.start(), tail.end(), bool(computed), "head"


def _computed_slice(text):
    """The first slice in text with a computed bound, as written, else None."""
    for begin, end, computed, _word in _slices(text):
        if computed:
            return text[begin:end].strip()
    return None


def _scripts(text, depth=0):
    """`text`, then every string in it that a shell is handed to run: the program
    of `bash -c '<script>'`, the words of eval, and the command that ssh, or a
    wrapper named for it, runs on the far side. Each is read the same way, three
    levels down."""
    yield text
    if depth == _SCRIPT_DEPTH or not _RUNS_A_STRING.search(text):
        return
    try:
        lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        lexer.commenters = ""
        words = list(lexer)
    except ValueError:
        return
    i = 0
    while i < len(words):
        head, inner, i = os.path.basename(words[i]), None, i + 1
        if head in _SHELLS and i + 1 < len(words) and _DASH_C_FLAG.match(words[i]):
            inner, i = words[i + 1], i + 2
        elif head == "eval" or _SSH.search(head):
            args = list(itertools.takewhile(lambda w: not _OPERATOR.fullmatch(w), words[i:]))
            inner, i = " ".join(args), i + len(args)
        if inner:
            yield from _scripts(inner, depth + 1)


def _command_words(stage):
    """The words of one command with its redirections, its leading assignments and
    whatever stands in front of it (env, sudo, time, if, then) taken off."""
    words, skip = [], False
    for word in stage.strip().rstrip(")'\"" + chr(96)).split():
        if skip:
            skip = False
        elif word == "\\":
            pass  # a line continuation
        elif _REDIRECTION.match(word):
            skip = bool(_BARE_REDIRECTION.match(word))  # its target is the next word
        elif words or not _ASSIGNMENT.match(word):
            words.append(word)
    while words and os.path.basename(words[0]) in _BEFORE_THE_COMMAND:
        del words[0]
        while words and (words[0].startswith("-") or _ASSIGNMENT.match(words[0])):
            del words[0]
    return words


def _shell_takes_pipe(args):
    """True when a shell given these arguments runs, or with -n checks, what the
    pipe hands it: no -c and no script file."""
    from_stdin, i = False, 0
    while i < len(args):
        arg = args[i]
        if arg in _STDIN_OPERANDS:
            return True
        if arg[:1] not in ("-", "+") or arg == "--":
            # a script file, unless -s made the operands its arguments
            return from_stdin or (arg == "--" and i + 1 == len(args))
        if not arg.startswith("--"):
            if "c" in arg:
                return False  # the program is the next word
            from_stdin = from_stdin or "s" in arg
            i += arg[-1] in "oO"  # -o pipefail: the option's name follows
        i += 1
    return True


def _python_flags(args):
    """How many leading words of args are options that name no program."""
    n = 0
    while n < len(args):
        if _NO_PROGRAM_FLAG.match(args[n]) or (args[n].startswith(_FLAG_WITH_VALUE) and len(args[n]) > 2):
            n += 1
        elif args[n] in _FLAG_WITH_VALUE:
            n += 2
        else:
            break
    return min(n, len(args))


def _program_from_pipe(stage):
    """How the advisory names a pipeline stage that takes its PROGRAM from the pipe
    (python3, py -3 -, bash, bash -n, a -c that parses stdin), else None. A stage
    that runs a program of its own reads the pipe as data: python3 mask.py,
    python3 -c "import json, sys ...", bash -n host.sh, bash -c '...'."""
    words = _command_words(stage)
    if not words:
        return None
    head, args = os.path.basename(words[0]), words[1:]
    if head in _SHELLS:
        if not _shell_takes_pipe(args):
            return None
        return "| " + " ".join([head] + [a for a in args if a[:1] in ("-", "+") and a not in _STDIN_OPERANDS])
    if not _PYTHON.match(head):
        return None
    flags = _python_flags(args)
    name, args = "| " + " ".join([head] + args[:flags]), args[flags:]
    if not args or args[0] in _STDIN_OPERANDS:
        return name
    if args[0] == "-m":
        if args[1:2] == ["py_compile"] and set(args[2:]) & set(_STDIN_OPERANDS):
            return name + " -m py_compile"
        return None
    if args[0].startswith("-c") and any(
            _PARSER_CALL.search(line) and _STDIN_READ.search(line) for line in stage.split("\n")):
        return name + " -c"
    return None


def _program_file(words):
    """The file a command runs or checks as its program (bash x, bash -n x,
    python3 x, python3 -m py_compile x, source x, ./x), else None."""
    if not words:
        return None
    head, args = os.path.basename(words[0]), words[1:]
    if head in _SHELLS:
        option_value = False
        for arg in args:
            if option_value:
                option_value = False
            elif arg[:1] not in ("-", "+"):
                return arg
            elif not arg.startswith("--"):
                if "c" in arg:
                    return None  # the program is a string
                option_value = arg[-1] in "oO"  # -o pipefail: the option's name follows
        return None
    if _PYTHON.match(head):
        args = args[_python_flags(args):]
        if args[:2] == ["-m", "py_compile"]:
            return args[2] if len(args) > 2 else None
        return args[0] if args and not args[0].startswith("-") else None
    if head in ("source", "."):
        return args[0] if args else None
    return words[0] if words[0].startswith(("./", "/")) else None


def _plain(path):
    path = path.strip("'\"")
    return path[2:] if path.startswith("./") else path


# How many pipelines back a closing brace looks for the slices of its group.
_GROUP_MAX = 8


def _grouped_slice(script, before):
    """The slice a { ...; } group hands on: the nearest one that ends a pipeline
    of the group and is not written to a file, so its output is the group's.
    before holds the pipelines in front of the closing brace; the walk stops
    where the group opens, after a keyword too (do {, then {)."""
    for stages in reversed(before):
        start, end = stages[-1]
        found = next(_slices(script, start, end), None)
        if found and not _WRITTEN_TO.search(script, found[1], end):
            return found
        if _command_words(script[stages[0][0]:stages[0][1]])[:1] == ["{"]:
            return None  # the group opened here
    return None


def _piped_program(script, pipelines):
    """A slice whose own pipeline hands it to an interpreter as its program."""
    for n, stages in enumerate(pipelines):
        for k, (start, end) in enumerate(stages[:-1]):
            found = next(_slices(script, start, end), None)
            if not found and k == 0 and script[start:end].strip() == "}":
                found = _grouped_slice(script, pipelines[max(0, n - _GROUP_MAX):n])
            if not found:
                continue
            for later_start, later_end in stages[k + 1:]:
                if later_start < found[1]:
                    continue  # the tail of a head|tail
                name = _program_from_pipe(script[later_start:later_end])
                if name:
                    return script[found[0]:found[1]].strip(), name
            break
    return None


def _substituted_program(script, pipelines):
    """A slice that opens a substitution standing where the program goes:
    bash -n <(sed ...), eval "$(sed ...)", python3 -c "$(sed ...)". A substitution
    handed as data to a program of the command's own (python3 x.py "$(sed ...)",
    diff <(sed ...) <(sed ...)) is not one."""
    for stages in pipelines:
        for start, end in stages:
            for opener in itertools.islice(_SUBSTITUTED_SLICE.finditer(script, start, end), 8):
                words = _command_words(script[start:opener.start()])
                if not words:
                    continue
                head, args = os.path.basename(words[0]), words[1:]
                if head not in _RUNS_ITS_OPERAND and not (
                        (head in _SHELLS or _PYTHON.match(head)) and all(a[:1] == "-" for a in args)):
                    continue
                found = next(_slices(script, opener.end(), end), None)
                if found and found[0] == opener.end():
                    return (script[found[0]:found[1]].strip(),
                            " ".join(words + [opener.group(0).strip() + "...)"]))
    return None


def _filed_program(script, pipelines):
    """Form C: a sed or head|tail slice written to a file that a later pipeline
    of the same script runs, checks or reads its program from."""
    written = {}
    for n, stages in enumerate(pipelines):
        first, end = stages[0][0], stages[-1][1]
        # Where the pipeline writes, found once: a search on from each slice to
        # the end of the pipeline took 14 s on one pipeline of 10,000 ranges.
        targets = list(_WRITTEN_TO.finditer(script, first, end))
        if not targets:
            continue
        starts = [t.start() for t in targets]
        for begin, stop, _computed, word in _slices(script, first, end):
            k = bisect.bisect_left(starts, stop)
            if word != "awk" and k < len(targets):  # an awk program holds a > of its own
                written.setdefault(_plain(targets[k].group(1)), (n, script[begin:stop].strip()))
    if not written:
        return None
    for n, stages in enumerate(pipelines):
        for start, end in stages:
            stage = script[start:end]
            words = _command_words(stage)
            ran = _program_file(words)
            if not ran and _program_from_pipe(stage):  # bash -s < x reads its program from x
                fed = _READ_FROM.search(stage)
                ran = fed and fed.group(1)
            hit = ran and written.get(_plain(ran))
            if hit and hit[0] < n:
                return hit[1], "%s (the file it was written to)" % " ".join(words[:4])
    return None


def _fed_program(text):
    """(slice, interpreter) when a slice is handed to an interpreter or syntax check
    as its program: through its own pipeline, as a substitution standing where the
    program goes, or through a file a later step runs. An interpreter named
    elsewhere in the command says nothing about the slice: bash -n host.sh; sed -n
    '1,30p' host.sh checks the whole file and prints thirty lines of it."""
    checks = [check for wanted, check in (
        (_PIPED_INTERPRETER.search(text), _piped_program),
        (_SUBSTITUTED_SLICE.search(text), _substituted_program),
        (">" in text and _RUNNER_WORD.search(text), _filed_program)) if wanted]
    if not checks:
        return None
    for script in _scripts(text):
        pipelines = _pipeline_stages(script)
        for check in checks:
            found = check(script, pipelines)
            if found:
                return found
    return None


def detect(text):
    """Return a finding dict when `text` hand-rolls embedded-block extraction.

    None means NO affirmative match -- callers must treat None as "say nothing",
    never as "inconclusive, warn anyway" (guard-2655).
    """
    if not text or not isinstance(text, str):
        return None
    if not _SLICE_COMMAND_WORD.search(text):
        return None
    text = _strip_heredoc_bodies(text)
    if _USES_HELPER.search(text):
        return None

    source, takers = _derived_lines(text)
    slice_ = len(takers) > 1 and _computed_slice(text)
    if slice_:
        return {
            "form": "derive+slice",
            "line_number_source": source,
            "line_range_slice": slice_,
            "helper": HELPER,
            "skill": SKILL,
            "guard": "guard-2222",
        }

    fed = _fed_program(text)
    if fed:
        return {
            "form": "slice+interpret",
            "line_number_source": None,
            "line_range_slice": fed[0],
            "interpreter": fed[1],
            "helper": HELPER,
            "skill": SKILL,
            "guard": "guard-2222",
        }
    return None


def advisory_text(finding):
    """One-paragraph advisory naming the helper. Shared by both consumers."""
    if finding["form"] == "derive+slice":
        seen = (f"deriving a line number ({finding['line_number_source']}) and "
                f"then slicing by it ({finding['line_range_slice']})")
    else:
        seen = (f"slicing a file by line range ({finding['line_range_slice']}) and "
                f"handing the result to {finding['interpreter']}")
    # Two readers, two tools. The helper extracts an embedded EXECUTABLE block
    # (a quoted or heredoc body inside a host script, a verify-learning check);
    # pointed at an ordinary function it answers "not found". Naming only the
    # helper sent a Body that was merely reading a Python file into 375 straight
    # "not found" answers (2026-11-24, ), so the reader is told too.
    return (
        f"[embedded-block-extraction] ADVISORY (guard-2222): this command is "
        f"{seen} -- the hand-rolled embedded-block extraction shape. If you are "
        f"pulling an embedded block (a heredoc or quoted script body, a "
        f"verify-learning check) out of a host file to RUN or syntax-check it, use "
        f"`bash {HELPER} --grammar shell --file <host> --open-marker \"<opener>\" "
        f"[--close-line <exact>]` (or the {SKILL} skill): a hand-rolled slice can "
        f"take the wrong byte range and report a defect the file does not have. "
        f"If you are only READING lines of a file, use the Read tool with an "
        f"offset and limit instead -- the helper cannot show an ordinary function "
        f"or code region and answers \"not found\". ADVISORY ONLY: your command "
        f"is running."
    )
