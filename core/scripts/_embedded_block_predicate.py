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

TWO FORMS, because requiring both halves in one command would miss bravo's:

  A. DERIVE+SLICE -- a line-number source (grep -n, awk print NR) AND a
     line-range slice (sed -n 'a,bp', awk NR>=a, head|tail) in the same command.
     Catches foxtrot and echo.
  B. SLICE+INTERPRET -- a line-range slice piped into an interpreter or syntax
     check (python3, bash -n, py_compile, ast.parse). Catches bravo, whose
     bounds came from an EARLIER read so no grep -n appears in the command at
     all. This is the form that manufactures the most convincing false evidence,
     because the interpreter's complaint names a real file and a real line.

SKIP, NEVER SWALLOW (guard-2655). On anything short of an affirmative match this
returns None. A structural scanner that runs forward on a partial match emits a
line-numbered accusation against a CORRECT file, which is worse than a miss: the
blamed author has nothing to fix and the cost repeats on every box, every run.
Both consumers are report-only for the same reason.

Pure and side-effect free: no I/O, no imports beyond `re`, so both consumers and
the tests exercise identical logic. Mirrors _swakeup_predicate.py, which is the
framework's existing gate+detective SSOT precedent.
"""

import re

HELPER = "core/scripts/extract-embedded-block.sh"
SKILL = "/extract-and-run-embedded-block"

# Already doing the right thing -- never advise against the helper itself.
_USES_HELPER = re.compile(r"extract[-_]embedded[-_]block")

# --- half 1: a line NUMBER is derived from a file -----------------------------
_LINE_NUMBER_SOURCE = (
    # grep -n / -nF / -Fn / --line-number  (short flags may be bundled)
    re.compile(r"\bgrep\b[^|;&\n]*(?:\s-\w*n\w*|\s--line-number)"),
    # awk '/pat/{print NR}'  -- asking awk which line matched
    re.compile(r"\bawk\b[^|;&\n]*\bprint\s+NR\b"),
)

# --- half 2: a file is SLICED by line range -----------------------------------
_LINE_RANGE_SLICE = (
    # sed -n '12,40p'  /  sed -n "$a,$b p"  /  sed -n "${a},${b}p"
    # A BOUND is a literal integer or a shell variable in either form. The
    # braced form is why this is spelled out rather than a loose [\w\}]+ class:
    # `${start}` opens with a brace, and a character class that accepts `}` but
    # not `{` silently fails to match the single most common way a script
    # carries computed bounds. Caught by this module's own positive control on
    # first run () -- the earlier tests passed only because their
    # slice half was matching the awk alternative instead.
    re.compile(r"\bsed\b[^|;&\n]*-n[^|;&\n]*?"
               r"(?:\$\{?\w+\}?|\d+)\s*,\s*(?:\$\{?\w+\}?|\d+)\s*p"),
    # awk 'NR>=12 && NR<=40'
    re.compile(r"\bawk\b[^|;&\n]*\bNR\s*(?:>=|>|==)"),
    # head -n 40 ... | tail -n 12
    re.compile(r"\bhead\b[^|;&\n]*-n[^|;&\n]*\|[^|;&\n]*\btail\b"),
)

# Both forms need a slice, and every slice alternative above opens on one of
# these command words, so a text that holds none of them as a whole word cannot
# match. detect() asks this first. The corpus audit calls detect() once per line
# of the repo, and sending every one of those windows through the heredoc strip,
# the pipeline scan and the regexes took the audit's own test 449 s on a Windows
# desktop, against the suite's limit of 600 s per test ().
# test_embedded_block_predicate.py holds this list to the alternatives.
_SLICE_COMMAND_WORD = re.compile(r"\b(?:sed|awk|head)\b")

# --- form B tail: the slice is handed to an interpreter or syntax check --------
_INTERPRETS = re.compile(
    r"\|\s*(?:python3?|py\s+-3|bash\s+-n|sh\s+-n)\b"
    r"|\bpy_compile\b|\bast\.parse\b|\bbash\s+-n\b"
)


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
_HEREDOC_TO_INTERPRETER = re.compile(r"\b(?:bash|sh)\b[^\n]*<<-?\s*['\"]?[A-Za-z_]")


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
        if _HEREDOC_TO_INTERPRETER.search(line):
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


def _matches(patterns, text):
    for p in patterns:
        m = p.search(text)
        if m:
            return m.group(0).strip()
    return None


# A slice that PAGES the line-number source's own output is not a file slice.
# `grep -n PAT host.py | sed -n '1,40p'` keeps the first 40 MATCH LINES -- the
# same as `| head -40` -- and no byte range of any file is cut, so it is not the
# guard-2222 shape. Measured 2026-11-24 on 11 worker Bodies: 94 of ~575
# advisories in 72 h fired on exactly this shape, and one Body ()
# then called the helper 376 times on a Python file -- 375 "not found" -- and
# lost the session's goal for hours. Only the measured form is exempt: a sed with
# literal integer bounds that reads the pipe (no file operand) from a `grep -n`
# that is the stage directly before it. A sed naming a file, a slice fed by
# `cat`, or any other slice in the same command still fires.
_PIPE_PAGE_SED = re.compile(
    r"^\s*sed\s+-n\s*(['\"]?)\s*\d+\s*,\s*\d+\s*p\s*\1\s*\)*\s*$"
)


def _pipeline_stages(text):
    """Yield each pipeline as a list of (start, end) stage spans, split on the
    UNQUOTED `|` (pipe) and on unquoted `;`, `&`, `||`, newline (pipeline ends).

    A real quote-state scan (single quotes literal, double quotes honour `\\`,
    a bare `\\` escapes one character) -- never quote-count parity (guard-1989).
    A `\\|` inside a grep pattern is therefore never read as a pipe."""
    pipelines, stages = [], []
    start = i = 0
    quote = None
    n = len(text)
    while i < n:
        c = text[i]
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
            start = i + 1
        elif c == "&" and (text[i - 1:i] in ("<", ">") or text[i + 1:i + 2] == ">"):
            pass  # a redirection (2>&1, &>f), not a command separator
        elif c in ";&\n" or (c == "|" and text[i + 1:i + 2] == "|"):
            stages.append((start, i))
            pipelines.append(stages)
            stages = []
            i += 1 if c == "|" or text[i + 1:i + 2] == "&" else 0
            start = i + 1
        i += 1
    stages.append((start, n))
    pipelines.append(stages)
    return pipelines


def _mask_pipe_pages(text):
    """`text` with every sed that pages a `grep -n`'s output blanked out, so the
    slice half below never matches it. Anything short of that exact shape is
    left as it was (guard-2655: an unsure parse changes nothing)."""
    spans = []
    for stages in _pipeline_stages(text):
        for (s0, e0), (s1, e1) in zip(stages, stages[1:]):
            if (_matches(_LINE_NUMBER_SOURCE, text[s0:e0])
                    and _PIPE_PAGE_SED.match(text[s1:e1])):
                spans.append((s1, e1))
    for s, e in reversed(spans):
        text = text[:s] + " paged-by-sed " + text[e:]
    return text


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
    text = _mask_pipe_pages(text)

    derive = _matches(_LINE_NUMBER_SOURCE, text)
    slice_ = _matches(_LINE_RANGE_SLICE, text)
    if not slice_:
        return None

    if derive:
        return {
            "form": "derive+slice",
            "line_number_source": derive,
            "line_range_slice": slice_,
            "helper": HELPER,
            "skill": SKILL,
            "guard": "guard-2222",
        }

    interp = _INTERPRETS.search(text)
    if interp:
        return {
            "form": "slice+interpret",
            "line_number_source": None,
            "line_range_slice": slice_,
            "interpreter": interp.group(0).strip(),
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
