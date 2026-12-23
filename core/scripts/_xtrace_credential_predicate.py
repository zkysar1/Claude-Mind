"""Single source of truth: "would this command trace a credential-loading script?"

Imported by:
  - xtrace-credential-gate.py   (Layer A -- enforce at PreToolUse[Bash])
  - xtrace-credential-audit.py  (Layer C -- observe drift when the hook fails open)

CRITICAL: do not duplicate these predicates inline anywhere else. If a third
caller needs the same check, import it from here. The layers MUST agree on what
"bad" means or the detective's signal diverges from the gate's enforcement.

THE HAZARD (guard-2846). Shell xtrace echoes every expanded command to stderr.
A script that sources the credential loader has every secret in its environment,
so tracing it prints them in plaintext into a transcript that persists. The
guardrail has been correct and complete since it was written; it sat at
times_active 17 / times_helpful 0, because its trigger fires only for someone
who ALREADY suspects the hazard. The pull toward xtrace is strongest when a
script fails SILENTLY -- no output, no error, nothing to search on -- which is
exactly when nothing prompts a retrieval. This module moves the defence to the
moment of use.

WHY THE PREDICATE RESOLVES THROUGH THE SOURCE EDGE, WHICH IS THE WHOLE DESIGN.
The leaking script does not read the credential file; it sources a loader that
does. MEASURED on this deployment 2026-09-06 (alpha worker): 30 scripts
source the loader, and a naive "does this file mention the credential file"
grep finds 5 of them. The other 25 -- including every canonical credential
wrapper the framework documents -- are invisible to it. A direct-read predicate
would therefore miss ~83% of the population, which is why the hop is mandatory
rather than a refinement.

AND WHY THE SOURCE LINE IS MATCHED BY LOADER NAME, NOT BY PARSING ITS PATH.
The dominant idiom is `source "$(dirname "${BASH_SOURCE[0]}")/_env.sh"`. A
path-parsing extractor that stops at the first whitespace sees `"$(dirname` and
silently drops it. Measured the same day: parsing the path found 17 sourcers,
matching the NAME found 30 -- a 43% undercount that omitted exactly the
canonical wrappers. Never reintroduce a structural path parse here.

EVERY NUMBER IN THIS FILE IS POINT-IN-TIME. RE-DERIVE, DO NOT TRUST.
The first draft of this docstring said 27 / 3 / 24 / ~89% / 14 / 48%, and the
blast-radius comment below said 33 (3.5%) and 587 (63%). All of them were wrong
within THREE HOURS -- not because anything regressed, but because the tree grew:
nine peer commits merged mid-session, plus this module's own new files. The
drift is not even in a consistent direction (the sourcer counts rose while the
no-exception blast radius FELL, 587 -> 554), so a reader cannot correct for it
by intuition. A count is the fastest-decaying part of a document and the part
that reads as most authoritative. Re-measure with `script_reaches_loader` over
`core/scripts/**/*.sh` plus `$WORLD_PATH/scripts/**/*.sh` before relying on any
figure here.
"""

import os
import re
import time
from bisect import bisect_right  # : cd-context boundary lookup

# A sibling in core/scripts; both importers put that directory on sys.path first.
from _path_helpers import normalize_msys_path

# ---------------------------------------------------------------- time budget

# A hook that outlives its budget only warns, and the command then runs unread
# (). The check therefore has a budget of its own, inside the hook's
# 15 s (core/config/hook-registry.json) with room for bash and python to start:
# past it the check raises CheckIncomplete and the caller refuses the command.
CHECK_BUDGET_S = 8.0


class CheckIncomplete(Exception):
    """The check ran out of time. A caller refuses the command, never approves it."""


def _tick(deadline):
    if deadline is not None and time.monotonic() >= deadline:
        raise CheckIncomplete("the xtrace check did not finish in {} s".format(CHECK_BUDGET_S))

# ---------------------------------------------------------------- xtrace side

# Shell invocations that can carry a trace flag. Anchored on word boundaries so
# `pushd`/`flash`/`bashful` cannot match.
_SHELL_WORD = r"(?:ba|z|k|a|da)?sh"

# `bash -x`, `sh -ex`, `bash -eux`, `/bin/bash -x`. The flag cluster must be a
# single dash followed by short flags including x. Deliberately NOT a bare `-x`
# anywhere: `tar -x`, `grep -x`, `chmod -x`, `test -x` and `unzip -x` are all
# common, harmless, and would make this gate a nuisance that gets switched off.
_SHELL_DASH_X = re.compile(
    r"(?:^|[\s;&|(])(?:[\w/.-]*/)?" + _SHELL_WORD + r"\b[^\n;&|]*?\s-[a-wyzA-WYZ]*x[a-wyzA-WYZ]*\b"
)

# `bash -o xtrace` / `sh --debug`-style long forms.
_SHELL_LONG_X = re.compile(
    r"(?:^|[\s;&|(])(?:[\w/.-]*/)?" + _SHELL_WORD + r"\b[^\n;&|]*?\s-o\s+xtrace\b"
)

# `set -x`, `set -ex`, `set -o xtrace`. `set +x` DISABLES tracing and must never
# match -- the +/- distinction is the whole difference between the hazard and
# the remedy, and several credential scripts carry `set +x` defensively.
_SET_X = re.compile(r"(?:^|[\s;&|(])set\s+-[a-wyzA-WYZ]*x[a-wyzA-WYZ]*\b")
_SET_O_X = re.compile(r"(?:^|[\s;&|(])set\s+-o\s+xtrace\b")

# Environment-level enablers. SHELLOPTS is read-only in bash but is honoured when
# exported into a child shell, and BASH_XTRACEFD redirects the trace stream --
# both reach the same leak by another door.
_ENV_ANCHOR = r"(?:^|[\s;&|(])(?:export\s+)?"
# ANCHORED LIKE ITS FOUR SIBLINGS, and it was not until 2026-09-06.
# Every other pattern here requires command position; this one required only a
# word boundary, so it matched the assignment inside ANY quoted string. Measured
# the moment the gate went live: it refused the command writing this module's own
# test file, whose only xtrace token was `SHELLOPTS=xtrace` inside a Python string
# literal. Anchoring loses no real invocation -- `VAR=x cmd`, `export VAR=x` and
# a line-leading assignment all sit at command position by construction.
_ENV_X = re.compile(
    _ENV_ANCHOR + r"SHELLOPTS=[^\s;&|]*xtrace"
    r"|" + _ENV_ANCHOR + r"BASH_XTRACEFD=")

_XTRACE_MATCHERS = (_SHELL_DASH_X, _SHELL_LONG_X, _SET_X, _SET_O_X, _ENV_X)


def has_xtrace(command):
    """True when `command` enables shell tracing by any of the known doors."""
    if not command or not isinstance(command, str):
        return False
    return any(m.search(command) for m in _XTRACE_MATCHERS)


# ------------------------------------------------------------ credential side

# Scripts whose whole job is to put secrets into the environment, or which read
# the credential file directly. A script REACHES this set if it sources one of
# them, directly or through a chain.
#
# `_env.sh` is the measured loader on this deployment: it exports every variable
# from the credential file into the environment, so a trace of anything that
# sourced it prints all of them. The credential FILE is included so a script
# that reads it without a loader is caught too.
LOADER_NAMES = ("_env.sh",)
CREDENTIAL_FILES = (".env.local", ".env.secret")

# A script that sources a credential FILE directly, rather than through the
# loader, is the same hazard by another door -- measured 2026-09-06: two do
# (one of them with `set -a`, which auto-exports every variable it reads).
#
# PATH-CONFIG EXCEPTION, and it is the single most consequential line in this
# module. `_paths.sh` sources `"$_MD_DIR/.env.local"` -- a PATH-CONFIG file in
# the .mind-data tier holding WORLD_PATH / META_PATH, not credentials -- and 497
# of 930 scripts in the two trees source `_paths.sh`. Counting it as a loader
# takes the blocked population from 36 (3.9%) to 554 (60%): a gate that refuses
# xtrace on essentially every script in the repo, which is a gate that gets
# switched off within a day (guard-1426: separate blocking scope from reporting
# scope on a codebase that already contains the pattern).
#
# DO NOT "FIX" THIS BY READING THE REDIRECT. The exception is NOT justified by
# `_paths.sh` sourcing inside `$( ... >/dev/null 2>&1 )`. That looks protective
# and is not: measured directly on 2026-09-06 with a sentinel value, a plain
# `. file` under `bash -x` and the redirected-subshell form BOTH leaked the
# value, 2 occurrences each. The redirect suppresses nothing. The exception
# rests only on WHAT that file holds (paths, not secrets) and on the blast
# radius above -- so if the .mind-data tier ever carries a credential, this
# entry must go, and the 63% becomes the price of correctness.
PATH_CONFIG_EXCEPTIONS = ("_paths.sh",)

# Explicit escape hatch: the CONSTRUCT `XTRACE_CREDENTIAL_GATE_OVERRIDE="<reason>"`
# (quoted, non-empty) at a shell-word boundary. NOT a bare token anywhere in the
# command -- that read a MENTION as an invocation and disarmed the gate
# (). Deliberate and auditable, never a silent fail-open.
OVERRIDE_TOKEN = "XTRACE_CREDENTIAL_GATE_OVERRIDE"

# : an override must be a CONSTRUCT the author had to build, never a
# NAME they could type in passing. `OVERRIDE_TOKEN in command` matched a trailing
# comment, a quoted string, or a heredoc of documentation, so the artifact most
# likely to name the bypass -- the runbook explaining it -- silently disarmed the
# gate. Shape adopted from the sibling that already does it right
# (marker-placement-gate.py:92): token + `=` + a NON-EMPTY quoted justification,
# which is also what makes the override auditable.
#
# The prefix is a shell-word boundary, NOT `^` and NOT a line anchor. rb-9764
# measured the cost of anchoring a command predicate at a command START: the
# fleet's dominant shape is `cd ... && VAR=v bash core/scripts/x.sh`, so a
# start-anchored test silently refuses every real invocation -- trading a silent
# bypass for a silently-unusable escape hatch, which is harder to notice because
# the gate then looks MORE protective than it is. `re.M` is likewise absent on
# purpose (guard-5706): with re.M, `^` matches EVERY line start, including lines
# inside a documentation heredoc, which would re-open the exact hole.
# The boundary also stops `FOO_XTRACE_CREDENTIAL_GATE_OVERRIDE="x"` from matching, which the sibling
# (reading FILE content, not a command line) does not need.
_OVERRIDE_RE = re.compile(
    r'(?:^|[\s;&|(])' + re.escape(OVERRIDE_TOKEN) + r'=(["\'])([^"\']+)\1'
)


def override_invoked(command) -> bool:
    """True only when the command INVOKES the override, not when it names it.

    Requires `XTRACE_CREDENTIAL_GATE_OVERRIDE="<non-empty reason>"` (single or double quotes) preceded by
    a shell-word boundary. A mention -- `# do not reach for XTRACE_CREDENTIAL_GATE_OVERRIDE here` -- has
    no `=` and is correctly refused. Measured residual, recorded rather than
    papered over: a line that writes the whole construct as an EXAMPLE
    (`# use XTRACE_CREDENTIAL_GATE_OVERRIDE="reason" to bypass`) still suppresses. Narrowing that
    further needs comment-state parsing of an arbitrary shell command, which is
    more fragile than the hole it would close.
    """
    if not isinstance(command, str):
        return False
    return bool(_OVERRIDE_RE.search(command))


# A `source`/`.` line that names a loader ANYWHERE on it. See the module
# docstring: matching the name rather than parsing the path is load-bearing.
_SOURCE_LINE = re.compile(r"^[^\n#]*?(?:^|[\s;&|(])(?:source|\.)\s+[^\n]*", re.M)

# Script tokens: anything ending in .sh. _script_tokens reads each one three ways
# and keeps every reading ():
#   1. _SCRIPT_TOKEN, the reading this module has always made, unchanged. It stops
#      at a colon and at a backslash, so `C:/kit/x.sh` reads as /kit/x.sh and
#      `C:\kit\x.sh` as x.sh.
#   2. The whole shell word up to its last .sh, read the way bash reads it
#      (_shell_unquote). Unquoted, `\\` is one backslash, `\ ` is a space and a
#      lone backslash is dropped, so `C:\kit\x.sh` names a file that is not there
#      (guard-581), while `C:\\kit\\x.sh` and `C:/kit/x.sh` name the kit script
#      whatever drive the hook runs on.
#   3. A whole quoted span, which can hold the spaces a word cannot.
# Keeping every reading means nothing the first one caught is lost, and a quoted
# COMMAND (sh -c "bash -x x.sh") still yields x.sh. Readings 2 and 3 cost time in
# proportion to the command's length: each character has one way to match and
# nothing follows the run to backtrack into.
# Reading 1 runs on each word cut at its last .sh and never on the whole command
# (). Its lazy run, greedy run and .sh cost time in the CUBE of a run of
# word characters that holds no .sh: 1,000 characters took 0.59 s on Linux
# 6.8.0-142 and 2.6 s on a desktop, and 4,000 did not finish in 120 s. A hook that
# outlives its 15 s budget only warns, so a traced command carrying such a run was
# let through. Every match ends in .sh and lies inside one _WORD_RUN match, whose
# character class holds _SCRIPT_TOKEN's, so the windowed scan returns the same
# (offset, token) pairs; test_xtrace_credential_gate.py proves it over 100,000
# random strings and the Bash lines of this repo. What remains is the regex's own
# cost INSIDE a word that holds .sh: a run of word characters, then a slash, then
# .sh in one word costs time in the SQUARE of the run (40,000 characters 2.0 s,
# 100,000 characters 12.6 s, 120,000 characters 18.9 s on that box).
_SCRIPT_TOKEN = re.compile(r"[\w./$~{}\"'-]*?[\w.-]+\.sh")
_WORD_RUN = re.compile(r"(?:[\w./$~{}\"':-]|\\.)+")
_QUOTED_SCRIPT = re.compile(r"\"[^\"\n]*\.sh\"|'[^'\n]*\.sh'")


def _is_prefix_class(c):
    """True if c is in the _SCRIPT_TOKEN prefix class [\\w./$~{}\"'-]."""
    return c.isalnum() or c == '_' or c in './$~{}"\'-'


def _is_middle_class(c):
    """True if c is in the _SCRIPT_TOKEN middle class [\\w.-]."""
    return c.isalnum() or c == '_' or c == '.' or c == '-'


def _script_token_scan(word):
    """Linear-time replacement for _SCRIPT_TOKEN.finditer(word).

    The regex [\\w./$~{}\"'-]*?[\\w.-]+\\.sh costs time in the SQUARE of a word's
    length when the word holds a long middle-class run before its .sh (40k chars:
    2.0 s, 100k: 12.6 s). This scanner produces identical (start, end) pairs in
    O(n log s) for s .sh positions:

    - Precompute all .sh start positions (word[p:p+3] == '.sh').
    - For each start i, walk j forward. Non-middle prefix chars extend the prefix.
      Each middle run [j, e) is checked for the LARGEST .sh position p with
      j < p <= e — the regex backtracks the greedy middle from longest, so the
      first hit is the largest p. Runs with no .sh are skipped whole (subsets
      would fail too), so cost is linear in the word length plus log s per run.
    - On a match, resume at the match end (finditer semantics).

    Differential-verified: 50k random words, exhaustive small alphabets, and
    the g-115-15599 test suite all produce identical readings.
    """
    from bisect import bisect_right

    n = len(word)
    if n < 3:
        return []

    # Precompute .sh positions
    sh_positions = [p for p in range(n - 2) if word[p:p + 3] == '.sh']
    if not sh_positions:
        return []

    results = []
    i = 0
    while i < n:
        if not _is_prefix_class(word[i]):
            i += 1
            continue

        # Walk forward from i to find the first match
        j = i
        matched = False
        match_end = -1
        while j < n:
            if not _is_prefix_class(word[j]):
                break  # no match starting at i
            if not _is_middle_class(word[j]):
                j += 1  # prefix absorbs non-middle char
                continue

            # Middle run [j, e)
            e = j
            while e < n and _is_middle_class(word[e]):
                e += 1

            # Find largest .sh position p with j < p <= e
            idx = bisect_right(sh_positions, e) - 1
            if idx >= 0 and sh_positions[idx] > j:
                p = sh_positions[idx]
                results.append((i, p + 3))
                matched = True
                match_end = p + 3
                break

            # No .sh in this run; skip to end (subsets would also fail)
            j = e
            if e >= n or not _is_prefix_class(word[e]):
                break
            j = e + 1

        i = match_end if matched else i + 1

    return results
# Reading 4 (): a shell word is every character up to whitespace or a
# shell metacharacter, so a path may hold + @ , = % or any other character, and a
# quote may split the extension (x.s"h"). The word is unquoted WHOLE before it is
# cut at its last .sh; cutting the raw word first never finds a split extension.
_CMD_WORD = re.compile(r"[^\s;&|<>()`]+")
# Reading 5 (): a quote-aware single-pass word scanner, because reading 4
# cuts a word at a space or metacharacter even when it is quoted or escaped, and
# cannot decode an ANSI-C span (x$'.sh').
_METACHARS = " \t\r\n;&|<>()`"
_ANSI_SIMPLE = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "e": "\x1b",
                "E": "\x1b", "f": "\f", "v": "\v", "\\": "\\", "'": "'", '"': '"', "?": "?"}
_ANSI_ESC = re.compile(r"x([0-9A-Fa-f]{1,2})|u([0-9A-Fa-f]{1,4})|U([0-9A-Fa-f]{1,8})|([0-7]{1,3})")


def _ansi_c(span):
    """The text of an ANSI-C span's body ($'...') with its escapes decoded."""
    out, i = [], 0
    while i < len(span):
        c = span[i]
        if c != "\\" or i + 1 >= len(span):
            out.append(c)
            i += 1
            continue
        nxt = span[i + 1]
        if nxt in _ANSI_SIMPLE:
            out.append(_ANSI_SIMPLE[nxt])
            i += 2
            continue
        m = _ANSI_ESC.match(span, i + 1)
        if m:
            try:
                out.append(chr(int(next(g for g in m.groups() if g), 16 if m.group(4) is None else 8)))
            except (ValueError, OverflowError):
                pass
            i = m.end()
            continue
        out.append(c + nxt)
        i += 2
    return "".join(out)


def _shell_words(text):
    """(offset, word) for every shell word in `text`, read the way bash reads it.

    A word ends at an unquoted, unescaped space or metacharacter. A quoted or
    escaped one stays inside the word, and quotes, escapes and ANSI-C spans are
    removed from what is returned. One pass: each character is visited once.
    """
    words, buf, start, i, n = [], [], None, 0, len(text)
    while i < n:
        c = text[i]
        if c in _METACHARS:
            if start is not None:
                words.append((start, "".join(buf)))
                buf, start = [], None
            i += 1
            continue
        if start is None:
            start = i
        if c == "\\":
            if i + 1 < n:
                buf.append(text[i + 1])
            i += 2
        elif c == "'":
            j = text.find("'", i + 1)
            j = n if j < 0 else j
            buf.append(text[i + 1:j])
            i = j + 1
        elif c == '"':
            j, seg = i + 1, []
            while j < n and text[j] != '"':
                if text[j] == "\\" and j + 1 < n and text[j + 1] in '$`"\\\n':
                    seg.append(text[j + 1])
                    j += 2
                else:
                    seg.append(text[j])
                    j += 1
            buf.append("".join(seg))
            i = j + 1
        elif c == "$" and i + 1 < n and text[i + 1] == "'":
            j = i + 2
            while j < n and text[j] != "'":
                j += 2 if text[j] == "\\" else 1
            buf.append(_ansi_c(text[i + 2:min(j, n)]))
            i = j + 1
        elif c == "$" and i + 1 < n and text[i + 1] == '"':
            i += 1
        else:
            buf.append(c)
            i += 1
    if start is not None:
        words.append((start, "".join(buf)))
    return words


def _shell_unquote(word):
    """`word` as bash passes it on: quotes removed, backslash escapes resolved.

    Unquoted, a backslash is dropped and the character after it kept. Inside
    double quotes it is dropped only before a dollar sign, a backtick, a double
    quote, a backslash or a newline. Inside single quotes it is literal. A quote
    still open at the end closes there: a scanned span can stop short of it.
    """
    out, quote, i = [], None, 0
    while i < len(word):
        c = word[i]
        if quote == "'":
            if c == "'":
                quote = None
            else:
                out.append(c)
        elif c == "\\" and i + 1 < len(word):
            if quote == '"' and word[i + 1] not in '$`"\\\n':
                out.append(c)
            else:
                i += 1
                out.append(word[i])
        elif c == '"' or (c == "'" and quote is None):
            quote = None if quote else c
        else:
            out.append(c)
        i += 1
    return "".join(out)


def _script_tokens(text):
    """(offset, path) for every reading of a script in `text`, in offset order.

    The offset is where the reading starts, so a caller can ask which `cd`s came
    before it.
    """
    found = set()
    for m in _WORD_RUN.finditer(text):
        word = m.group(0)
        end = word.rfind(".sh")
        if end > 0:
            word = word[:end + 3]
            found.add((m.start(), _shell_unquote(word)))
            # : _script_token_scan is a linear-time replacement for
            # _SCRIPT_TOKEN.finditer(word). The regex costs O(n^2) on a long
            # middle-class run before .sh; the scanner produces identical pairs
            # in O(n log s). Differential-verified against the regex.
            for start, end_pos in _script_token_scan(word):
                found.add((m.start() + start, word[start:end_pos].strip("\"'")))
    found.update((m.start(), _shell_unquote(m.group(0))) for m in _QUOTED_SCRIPT.finditer(text))
    for m in _CMD_WORD.finditer(text):
        word = _shell_unquote(m.group(0))
        end = word.rfind(".sh")
        if end > 0:
            found.add((m.start(), word[:end + 3]))
    for start, word in _shell_words(text):
        end = word.rfind(".sh")
        if end > 0:
            found.add((start, word[:end + 3]))
    return sorted(found)

# Depth cap for the source walk. Measured depth on this deployment is 1; the cap
# exists so a cycle or a pathological chain cannot stall a PreToolUse hook.
MAX_SOURCE_DEPTH = 4


def _read(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return None


def _names_loader(text, filename=""):
    """True when a source/. line in `text` names a loader or a credential file.

    Both checks are confined to SOURCE LINES, never the whole file. A bare
    substring scan over the text flags every script that merely MENTIONS the
    credential path -- an existence check, a scrub, a gitignore entry -- and
    measured 2026-09-06 that is 26 scripts against 2 real ones. It also matches
    the explanatory comment as readily as the code (guard-1099), which added 4
    more. `_SOURCE_LINE` already excludes comment lines.
    """
    if os.path.basename(filename) in PATH_CONFIG_EXCEPTIONS:
        return False
    for line in _SOURCE_LINE.findall(text):
        if any(name in line for name in LOADER_NAMES):
            return True
        if any(cf in line for cf in CREDENTIAL_FILES):
            return True
    return False


def _sourced_paths(text, base_dir):
    """Resolve the source targets of `text` that we can actually locate on disk.

    Best-effort BY DESIGN: an unresolvable `$(...)`-built path yields nothing
    here, and that is safe because the loader NAME check above already fired for
    the common idiom. This walk only has to catch a chain one hop longer.
    """
    out = []
    for line in _SOURCE_LINE.findall(text):
        for _, cand in _script_tokens(line):
            if "$" in cand or "{" in cand:
                cand = os.path.basename(cand)
            if not cand:
                continue
            cand = normalize_msys_path(cand)
            for probe in (
                os.path.join(base_dir, cand),
                os.path.join(base_dir, os.path.basename(cand)),
            ):
                if os.path.isfile(probe):
                    out.append(os.path.realpath(probe))
                    break
    return out


def script_reaches_loader(path, _depth=0, _seen=None):
    """True when `path` sources a credential loader, directly or transitively."""
    if _depth > MAX_SOURCE_DEPTH:
        return False
    real = os.path.realpath(path)
    _seen = _seen if _seen is not None else set()
    if real in _seen:
        return False
    _seen.add(real)
    text = _read(real)
    if text is None:
        return False
    if os.path.basename(real) in LOADER_NAMES:
        return True
    if _names_loader(text, real):
        return True
    base_dir = os.path.dirname(real)
    for child in _sourced_paths(text, base_dir):
        if script_reaches_loader(child, _depth + 1, _seen):
            return True
    return False


# ----------------------------------------------- where the shell will look ()
#
# A script in a kit directory under the world tree is reached by two spellings
# this module could not resolve, and the traced command was approved: a relative
# path after `cd <dir> &&`, and a path led by a variable
# (`"$WORLD_PATH/<kit>/<script>.sh"`). A worker traced one that sources the loader
# and the trace file took the loader's exports in plaintext.
#
# THE VARIABLE SOURCE IS THE HOOK'S OWN ENVIRONMENT, NEVER THE COMMAND'S TEXT.
# `WORLD_PATH=/nonexistent; bash -x "$WORLD_PATH/..."` would, if the text were
# believed, send the check at a directory that holds nothing and approve the
# trace. Text assignments are therefore not read: a reference the environment does
# not define stays unresolved and the lookup falls back to the basename search
# that existed before. `env` is a parameter because the process asking is not
# always the hook ( moves this gate onto the daemon, whose environment
# is its own); the process environment is only the default.
#
# `cd` IS A UNION, NOT A SIMULATION. A command can `cd` inside `( )`, after `||`,
# or into a directory that is not there, so the directory the script is reached
# from cannot be known from the text. Every directory a `cd`/`pushd` before the
# script could have left the shell in is a candidate, cumulative and alone, latest
# first: a wrong guess costs one stat, a missed trace costs a credential in a
# transcript. A `cd` inside quotes or a comment counts too (`bash -c` runs it),
# unless it comes straight after the opening quote (`bash -c "cd b && ..."`, not
# read). Not read either: `cd -`, a bare `cd`, and a target that still holds an
# unresolved variable or `$(...)`, which leaves the shell where it was. Also not
# covered, stated rather than implied: `env -C`, a directory changed in an EARLIER
# Bash call, and a variable the command itself assigns.
#
# ON WINDOWS a path can also arrive as /c/..., Git Bash's MSYS spelling, which
# Windows python reads as C:\c\.... Every cd target, every expanded token and
# every source target therefore goes through _path_helpers.normalize_msys_path,
# which converts only when the C:/ form exists and returns the value unchanged
# off Windows (, guard-2251).
_VAR_REF = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")

# A `cd`/`pushd` at a shell-word boundary, and its first argument.
_CD = re.compile(
    r"(?:^|[\s;&|(])(?:cd|pushd)\s+(?:--\s+)?(\"[^\"\n]*\"|'[^'\n]*'|[^\s;&|()<>\"']+)"
)


def _expand_vars(text, env=None):
    """`text` with each $NAME / ${NAME} filled in from `env`, or None when it cannot be.

    None means a reference is unset or empty, or something the hook does not
    evaluate is left ($(...), ${X:-y}, $0). Callers fall back; none of this is
    ever a reason to approve (g-115-14188, pinned by the unresolvable-name test).
    """
    env = os.environ if env is None else env
    unresolved = []

    def value(m):
        v = env.get(m.group(1) or m.group(2))
        if not v:
            unresolved.append(m.group(0))
            return m.group(0)
        return v

    out = _VAR_REF.sub(value, text)
    if unresolved or "$" in out or "{" in out:
        return None
    return out


# A cd chain longer than this cannot be opened (Linux PATH_MAX is 4096), so a step
# that would pass it restarts the chain at its own argument. Without the bound a
# long run of relative cds builds paths whose total size grows with its square.
_MAX_DIR_CHARS = 4096


def _cd_target(raw, env):
    """The path one cd argument names: None when the hook cannot read it (an unset
    variable, `$(...)`, an empty string), "-" for `cd -`."""
    arg = _expand_vars(raw.strip("\"'"), env)
    if not arg:
        return None
    return arg if arg == "-" else normalize_msys_path(arg)


def _extend(chain, arg):
    """`chain` after one more cd: a linked list of (cumulative dir, own arg, earlier)."""
    here = arg if chain is None or os.path.isabs(arg) else os.path.join(chain[0], arg)
    return (here if len(here) <= _MAX_DIR_CHARS else arg, arg, chain)


def _dirs_of(chain):
    """A chain's candidate dirs: the latest step first, its cumulative dir then its
    own argument, then the earlier steps, each once."""
    out, seen = [], set()
    while chain is not None:
        here, arg, chain = chain
        for d in (here, arg):
            if d not in seen:
                seen.add(d)
                out.append(d)
    return out


def _cd_dirs(prefix, env=None):
    """Directories the shell may be standing in after the `cd`s in `prefix`.

    Each cumulative (`cd a && cd b` -> a/b) and each alone (`(cd a); cd b` -> b),
    the latest first, because the latest is most often the real one. THE REFERENCE
    reading of the text before a script: quotes and comments are not special, so
    a quote still open at the cut hides no cd inside it, and a target the hook
    cannot read leaves the shell where it was (g-378-19637).
    """
    env = os.environ if env is None else env
    chain = None
    for m in _CD.finditer(prefix):
        arg = _cd_target(m.group(1), env)
        if arg and arg != "-":
            chain = _extend(chain, arg)
    return _dirs_of(chain)


def _word_skeleton(text, at=None, deadline=None):
    """`text` with quoted spans masked so the cd regex sees command structure.

    Appends to `at`, when given, the offset in `text` of each character returned,
    so a match here can be placed in the command (g-378-19637).

    A `cd` written inside a quoted argument (`cd "$(cd KIT && bash -x s.sh)"`)
    is not a command boundary itself, but the text before the inner token still
    holds it -- the old per-token `_cd_dirs(command[:start])` rescan saw it,
    because it matched against raw text and its prefix cut landed INSIDE the
    quoted argument. A plain mask (excise every quoted span) would lose that
    inner cd, and preserving the quoted span verbatim lets the OUTER cd's greedy
    quoted alternative swallow it.

    The skeleton solves this by distinguishing two cases:

    1. A quoted span WITHOUT command substitution (`cd "/path/to/kit"`) is a
       plain argument. Emit it verbatim so the cd regex matches and resolves it.

    2. A quoted span WITH command substitution (`cd "$(cd KIT && bash -x s.sh)"`)
       has an inner command boundary. Mask the outer quoted span's contents to a
       single boundary char (the quote itself), but keep the `$(...)` / backtick
       interior visible with its parens as boundaries. The outer cd's quoted
       alternative then matches only up to the `$(` boundary, and the inner cd is
       matched separately at its real offset -- matching the old per-token rescan,
       whose raw-text prefix cut landed inside the quoted argument and saw
       `cd KIT` (measured: state ['KIT'] on the fixture) (g-378-19605).
    """
    out, i, n = [], 0, len(text)
    at = [] if at is None else at

    def emit(chunk, pos):
        out.append(chunk)
        at.extend(range(pos, pos + len(chunk)))

    while i < n:
        _tick(deadline)
        c = text[i]
        if c == "\\":
            emit(c, i)
            if i + 1 < n:
                emit("x", i + 1)
            i += 2
            continue
        if c == "$" and i + 1 < n and text[i + 1] == "(":
            # Command substitution: emit verbatim, recurse into interior.
            emit(text[i:i + 2], i)
            i += 2
            depth = 1
            while i < n and depth:
                if text[i] == "(":
                    depth += 1
                elif text[i] == ")":
                    depth -= 1
                emit(text[i], i)
                i += 1
            continue
        if c == "`":
            # Backtick command substitution: emit verbatim.
            emit(c, i)
            i += 1
            while i < n and text[i] != "`":
                if text[i] == "\\" and i + 1 < n:
                    emit(text[i:i + 2], i)
                    i += 2
                    continue
                emit(text[i], i)
                i += 1
            if i < n:
                emit("`", i)
                i += 1
            continue
        if c in "\"'":
            q = c
            j = i + 1
            # Scan the quoted span to check if it contains $( or `, AND find
            # the closing quote. We must scan the whole span to know if it's
            # properly terminated.
            has_cmd_subst = False
            while j < n and text[j] != q:
                if text[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                if text[j] == "$" and j + 1 < n and text[j + 1] == "(":
                    has_cmd_subst = True
                    # Skip the entire command substitution to continue scanning.
                    j += 2
                    depth = 1
                    while j < n and depth:
                        if text[j] == "(":
                            depth += 1
                        elif text[j] == ")":
                            depth -= 1
                        j += 1
                    continue
                if text[j] == "`":
                    has_cmd_subst = True
                    # Skip the entire backtick substitution.
                    j += 1
                    while j < n and text[j] != "`":
                        if text[j] == "\\" and j + 1 < n:
                            j += 2
                            continue
                        j += 1
                    if j < n:
                        j += 1
                    continue
                j += 1
            if j < n and text[j] == q:
                # End of quoted span found.
                if not has_cmd_subst:
                    # Plain quoted argument: emit verbatim.
                    emit(text[i:j + 1], i)
                    i = j + 1
                    continue
                # Quoted span with command substitution: mask outer, keep inner visible.
                # Re-scan and emit $( / backtick interiors verbatim, mask plain content.
                j = i + 1
                while j < n and text[j] != q:
                    if text[j] == "\\" and j + 1 < n:
                        j += 2
                        continue
                    if text[j] == "$" and j + 1 < n and text[j + 1] == "(":
                        emit(text[j:j + 2], j)
                        j += 2
                        depth = 1
                        while j < n and depth:
                            if text[j] == "(":
                                depth += 1
                            elif text[j] == ")":
                                depth -= 1
                            emit(text[j], j)
                            j += 1
                        continue
                    if text[j] == "`":
                        emit("`", j)
                        j += 1
                        while j < n and text[j] != "`":
                            if text[j] == "\\" and j + 1 < n:
                                j += 2
                                continue
                            emit(text[j], j)
                            j += 1
                        if j < n:
                            emit("`", j)
                            j += 1
                        continue
                    j += 1
                # Mask the remaining plain-quote content to the quote char itself.
                out.append(q + q)
                at.extend((j, j))
                i = j + 1
                continue
            # Unterminated quote: fall through and emit the char.
            emit(c, i)
            i += 1
            continue
        emit(c, i)
        i += 1
    return "".join(out)


def _skeleton_cds(command, env, deadline=None):
    """(ends, chains) of the second reading, in `command`'s offsets.

    Read over _word_skeleton, where a quoted span holding a substitution keeps
    only the substitution, so words quoted beside it cannot bend the chain
    (g-378-19605). A target the hook cannot read leaves this reading with no
    directory until the next cd, so the script is looked for from the project
    root and search dirs, which the first reading (_cd_dirs) skips when an
    earlier directory holds a file of that name.
    """
    at = []
    skeleton = _word_skeleton(command, at, deadline)
    ends, chains, chain = [], [], None
    for m in _CD.finditer(skeleton):
        _tick(deadline)
        arg = _cd_target(m.group(1), env)
        if arg == "-":
            continue
        if arg:
            chain = _extend(chain, arg)
        ends.append(at[m.end() - 1] + 1)
        chains.append(chain if arg else None)
    return ends, chains


def _token_dirs(command, env=None, deadline=None):
    """(offset, path, dirs, skeleton_dirs) for every script named in `command`.

    `dirs` is exactly _cd_dirs(command[:offset]), built in one pass (g-115-15890):
    the cds that end before a script are the ones its prefix holds, so only a
    script named INSIDE a cd's quoted argument needs a scan of its own.
    `skeleton_dirs` is the second reading (_skeleton_cds). A script is refused
    when either list leads to it.
    """
    env = os.environ if env is None else env
    starts, ends, chains, chain = [], [], [], None
    for m in _CD.finditer(command):
        _tick(deadline)
        arg = _cd_target(m.group(1), env)
        if arg and arg != "-":
            chain = _extend(chain, arg)
        starts.append(m.start())
        ends.append(m.end())
        chains.append(chain)
    skeleton_ends, skeleton_chains = _skeleton_cds(command, env, deadline)

    # Tokens come in offset order, so the last list of each reading is the only
    # one worth keeping: memory stays one list deep however long the chain.
    def dirs_of(last, at_chain):
        if last[0] is not at_chain:
            last[:] = at_chain, _dirs_of(at_chain)
        return last[1]

    raw_last, skeleton_last = [None, []], [None, []]

    for start, path in _script_tokens(command):
        _tick(deadline)
        k = bisect_right(ends, start)
        if k < len(ends) and starts[k] < start:
            own = _cd_dirs(command[:start], env)
        else:
            own = dirs_of(raw_last, chains[k - 1] if k else None)
        j = bisect_right(skeleton_ends, start)
        yield start, path, own, dirs_of(skeleton_last, skeleton_chains[j - 1] if j else None)


def _candidate_paths(cand, project_root, search_dirs, env=None, cds=()):
    """Where `cand` could be opened from, likeliest first. Lazy: the caller stops
    at the first that exists, and a long cd chain makes the list long."""
    # What the shell will actually open comes first: the spelling with the hook's
    # variables filled in, joined to each directory a `cd` may have left it in.
    # The basename search below is the old behaviour and still runs after it.
    full = _expand_vars(cand, env)
    if full:
        full = normalize_msys_path(full)
        if os.path.isabs(full):
            yield full
        else:
            for d in cds:
                for base in ([d] if os.path.isabs(d) else [os.path.join(project_root, d), d]):
                    yield os.path.join(base, full)
    if "{" in cand and "$" not in cand and cand:
        # A brace that is not a ${...} expansion is a literal character of the path
        # (or a brace expansion): probe the spelling as written before the basename.
        yield cand
        if not os.path.isabs(cand):
            yield os.path.join(project_root, cand)
            yield from (os.path.join(d, cand) for d in cds)
    if "$" in cand or "{" in cand:
        cand = os.path.basename(cand)
    if not cand:
        return
    yield cand
    if not os.path.isabs(cand):
        yield os.path.join(project_root, cand)
        for d in search_dirs:
            yield os.path.join(d, os.path.basename(cand))


def credential_scripts_in(command, project_root=".", search_dirs=(), env=None, deadline=None):
    """Return the scripts named in `command` that reach a credential loader.

    Order-preserving and de-duplicated, so the deny message can name them in the
    order the author wrote them. Raises CheckIncomplete past `deadline`, by
    default CHECK_BUDGET_S from now.
    """
    if not command or not isinstance(command, str):
        return []
    if deadline is None:
        deadline = time.monotonic() + CHECK_BUDGET_S
    hits, seen = [], set()
    for _start, path, dirs, skeleton_dirs in _token_dirs(command, env, deadline):
        for cds in (dirs,) if skeleton_dirs == dirs else (dirs, skeleton_dirs):
            for probe in _candidate_paths(path, project_root, search_dirs, env, cds):
                _tick(deadline)
                if not os.path.isfile(probe):
                    continue
                real = os.path.realpath(probe)
                if real not in seen and script_reaches_loader(real):
                    seen.add(real)
                    hits.append(real)
                break
    return hits


_HEREDOC_OPEN = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")
_INTERPRETER_ON_LINE = re.compile(r"(?:^|[\s;&|(])(?:[\w/.-]*/)?" + _SHELL_WORD + r"\b")


def strip_heredoc_bodies(command):
    """Drop heredoc bodies that are being WRITTEN OUT rather than executed.

    A heredoc body headed for a file is DATA. Writing a test, a guardrail or a
    convention that quotes an offending shape as an EXAMPLE is not running it,
    and a gate that refuses its own documentation cannot coexist with its own
    maintenance -- it gets overridden as a reflex, and a reflex override is
    indistinguishable from no gate at all. Measured here: the command that
    authored this module's test file was refused.

    The body is KEPT whenever the opening line names a shell (`bash <<EOF`,
    `cat <<EOF | bash`), because there the body IS the command. That closes the
    obvious evasion structurally, so the exemption never rests on an argument
    about who would bother to use it.
    """
    out, lines, i = [], command.split("\n"), 0
    while i < len(lines):
        line = lines[i]
        out.append(line)
        m = _HEREDOC_OPEN.search(line)
        i += 1
        if not m:
            continue
        delim, executed = m.group(2), bool(_INTERPRETER_ON_LINE.search(line))
        while i < len(lines) and lines[i].strip() != delim:
            if executed:
                out.append(lines[i])
            i += 1
        if i < len(lines):
            out.append(lines[i])
            i += 1
    return "\n".join(out)


def offending(command, project_root=".", search_dirs=(), env=None):
    """The gate's whole question, in one call.

    Returns the list of credential-reaching scripts this command would trace --
    empty when the command is safe, when tracing is absent, or when the override
    is INVOKED as `XTRACE_CREDENTIAL_GATE_OVERRIDE="<reason>"` (a bare mention of
    the token does NOT suppress -- g-115-10247). Both conditions are required: xtrace alone is fine, and
    running a credential script without tracing is the normal case.

    `env` is the environment `$NAME` references resolve from (g-115-14188): the
    hook's own, by default this process's. A caller answering for another process,
    as the daemon path of g-115-12621 would, passes that process's environment.

    Raises CheckIncomplete when the check cannot finish within CHECK_BUDGET_S:
    the caller refuses the command (g-378-19637).
    """
    if not command or not isinstance(command, str):
        return []
    deadline = time.monotonic() + CHECK_BUDGET_S
    # Strip heredoc BODIES before the override test, not after (fresh-eyes,
    # ). A heredoc body is DATA the command writes, not command text:
    # a runbook documenting the correct invocation form would otherwise disarm
    # the gate for the very command that writes it -- the self-inflicted-by-
    # documentation shape this goal was filed on, narrowed by the construct
    # requirement but not closed by it. Measured: `cat > runbook.md <<'EOF' ...
    # TOKEN="reason" ... EOF` + a real traced credential script returned [].
    scanned = strip_heredoc_bodies(command)
    if override_invoked(scanned):
        return []
    if not has_xtrace(scanned):
        return []
    return credential_scripts_in(scanned, project_root, search_dirs, env, deadline)
