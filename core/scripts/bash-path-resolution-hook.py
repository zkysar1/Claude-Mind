#!/usr/bin/env python3
"""PreToolUse[Bash] hook — L1 path-resolution enforcement (Bash sibling).

Closes the gap where Write/Edit/MultiEdit are checked by
path-resolution-hook.py but Bash mkdir/heredoc/redirect/cp/mv/touch/tee
operations creating NEW top-level entries under governed roots are not.

Origin: 2026-05-21. The rotate-lambda-common-pat.sh script landed at
`agents/alpha/scripts/` (new top-level under bound agent dir) via a Bash
heredoc, which path-resolution-hook.py doesn't see (it only fires on
Write/Edit/MultiEdit).

Scope (narrow on purpose to minimize false positives):

  1. Absolute paths anywhere in the bash command, hitting is_new_toplevel
     under WORLD_PATH / META_PATH / bound-agent-dir.
  2. Relative paths of the shape `agents/<bound-agent>/<NEW_SEGMENT>/...`
     (treated as relative-to-PROJECT_ROOT — the dominant Bash-cwd case).
  3. Absolute write targets OUTSIDE every allowed root (g-115-3338) — the
     tool-surface parity branch, without which the same write was refused on
     the Edit surface and approved here minutes later. Both branches DENY.

Both refusals key on WRITE INTENT, never on the mere presence of a path: an
Edit is a write by definition, while a shell command's write intent is
INFERRED, so it can be inferred wrongly. Three mechanisms bound that
inference — heredoc bodies and quoted payload spans are stripped as DATA
before extraction, and verbs/redirect operators are matched only OUTSIDE
quoted spans, with a bounded `bash -c "..."` allowlist that descends into a
quoted command that really is executed locally (g-115-3349). The branch-3
deny was demoted to a stderr advisory for one iteration while those FP classes
were open; it was restored only after a full-corpus replay measured BOTH
directions (see the comment at the branch itself, and
core/scripts/bash-hook-corpus-replay.py).

Container-exec argv — DECISION (g-115-10588): APPROVED AS REMOTE. The argv
after `lxc exec` or `docker exec`, up to the end of that simple command, is
the container's command line. It runs in the container's own mount namespace,
so its paths are not this machine's paths; that is the same position as a
quoted `ssh` argument. What stays local inside such a command is what this
machine's shell does itself: redirects, and any `$( )`, backtick or process
substitution. Accepted false negative: a bind mount can alias a host
directory into the container, the same trade `ssh localhost` already makes.
Mechanics, and why the prefix is matched anywhere outside quotes rather than
only at command position, are in container_exec_regions().

OUT of scope (intentional — too false-positive-prone):

  - `cd /other-path && mkdir foo` — cwd changes that move the relative
    base outside PROJECT_ROOT. Caught only via absolute-path detection.
  - Random relative paths that don't match the `agents/...`/`world/...`/
    `meta/...` prefix shape.
  - Process substitution (`>(...)`) and `<(...)` constructs.
  - Path components inside variable expansions (`$DIR/foo`).
  - String-executing commands other than a bash/sh/zsh/dash `-c` (`eval`,
    `su -c`, `watch`): their quoted argument is data like any other quoted
    argument, and so is a `bash -c` nested inside it (g-115-10588).

SAFETY: fail open on ANY error. Empty stdout + exit 0 = approve. Same
contract as path-resolution-hook.py.
"""

import os
import re
import shlex
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hook_helpers import (  # noqa: E402
    PASS_RESULT,
    advisory_result,
    deny_result,
    finish,
    stdin_json_or_approve,
)
# Root resolution is SHARED with path-resolution-hook.py () so the
# two surfaces cannot drift. These five were duplicated verbatim in both hooks
# — verified semantically identical before consolidating.
from _path_roots import (  # noqa: E402
    compute_allowed_roots,
    cross_agent_advisory,
    cross_agent_owner,
    is_harness_scratchpad,
    is_new_toplevel,
    is_system_temp,
    is_under,
    is_write_exempt_sink,
    norm_path,
    one_home_deny_reason,
    read_paths_conf,
    retired_scratch_redirect,
    scratch_home,
    scratch_home_for,
    scratchpad_deny_reason,
)

# Sync with path-resolution-hook.py / _paths.py.
AGENTS_PARENT_DIR = "agents"
SESSIONS_DIRNAME = "sessions"


def _named_by_an_agent(project_root, folder):
    """Does some agent's local-paths.conf name this folder as its world or meta?"""
    for conf in Path(project_root, AGENTS_PARENT_DIR).glob("*/local-paths.conf"):
        paths = read_paths_conf(str(conf))
        for named in filter(None, (paths.get("WORLD_PATH"), paths.get("META_PATH"))):
            try:
                if norm_path(named) == norm_path(folder) or os.path.samefile(os.path.join(project_root, named), folder):
                    return True
            except OSError:
                pass
    return False


def _root_in_use(project_root, paths, label, sub):
    """The world or meta that the scripts use: once .mind-data/ is there it decides, and not the agent's conf (_paths.sh)."""
    mind_data = os.path.join(project_root, ".mind-data")
    if not os.path.isdir(mind_data):
        return paths.get(label) or ""
    return read_paths_conf(os.path.join(mind_data, ".env.local")).get(label) or os.path.join(mind_data, sub)


def _is_a_memory(folder):
    """Has a setup made one of it? The same question as _vp_memory in validate-paths.sh. Asked under both spellings of
    the folder: Git Bash writes /c/mind for what Windows calls C:/mind."""
    return any(os.path.isfile(os.path.join(name, file)) for name in (folder, norm_path(folder))
               for file in ("knowledge/tree/_tree.yaml", "strategy-archive.yaml"))


def _put_away(project_root, sub):
    """The last step for a folder that nobody uses. A disk of its own (a container's /workspace) has no lasting place beside it."""
    root = os.path.realpath(project_root)
    if os.stat(root).st_dev != os.stat(os.path.dirname(root)).st_dev:
        return ("Ask the user for a place that lasts, and move it there: this project is a disk of its own, and what lies "
                "beside it can be gone with the container.")
    return (f"In the project's folder, run (a full path outside the project is refused below, this relative one is not):\n"
            f"  mv {sub} \"../{os.path.basename(root)}-{sub}-set-aside\"")


def _resolve_agent_dir(project_root, agent):
    if AGENTS_PARENT_DIR:
        return os.path.join(project_root, AGENTS_PARENT_DIR, agent)
    return os.path.join(project_root, agent)


# Regex catalog of write-creating bash constructs. Each pattern extracts
# the destination path as group 1.
#
# Notes:
#   - `mkdir -p? <path>` — first non-flag arg is the dir to create.
#   - `touch <path>` — first arg.
#   - `cp [-flags] <src> <dst>` — last arg is the destination.
#   - `mv [-flags] <src> <dst>` — last arg is the destination.
#   - `> <path>` or `>> <path>` — file redirect. Excluded: `2>`, `&>`,
#     `>(...)` (process substitution), `2>&1`. Patterns require whitespace
#     before > to avoid matching `1>`/`2>`.
#   - `tee [-a] <path>` — destination.
#
# Path-token character class. Includes:
#   . / - _ ~ alphanumeric    — normal POSIX path components
#   :                         — Windows drive prefix (C:/…) and rare colon-bearing names
# Excludes:
#   $   — variable expansion is out of scope (would over-capture)
#   <   — would catch heredoc delimiters inadvertently
#   \\  — backslash-quoted spaces; rare and Windows-translation lossy
PATH_CHARS = r'[A-Za-z0-9_.:/~\-]'

# Flag-token pattern. Handles three shapes:
#   1. Short flags: -p, -pv, -laR
#   2. Long flags: --parents, --no-clobber, --preserve=mode
#   3. End-of-flags marker: bare --
#
# Earlier versions matched only `-[a-zA-Z]+` which let `mkdir --parents <path>`
# slip past the hook entirely — the engine would greedily consume `--parents`
# as the path token via PATH_CHARS (which includes `-`), then fail the
# governed-root check on the non-path string and approve the write. Likewise
# `mkdir -- <path>` (end-of-flags) bypassed because `--` was consumed as the
# path token. Both confirmed during fresh-eyes review 2026-05-21.
FLAG_TOKENS = r'(?:--?[a-zA-Z][a-zA-Z0-9=._-]*\s+|--\s+)*'

# One target per match: dd's `of=` and a redirect. cp/mv/install write to an
# operand, which _copy_targets reads as the shell splits it.
# mkdir/touch/tee take MULTIPLE positional args, each a target — handled
# separately in extract_targets so we don't miss `mkdir EXISTING NEW`
# (H12, fresh-eyes review 2026-05-21). The previous single-arg regex captured
# only the FIRST positional arg, leaving downstream args unchecked: cruft
# created via the second arg satisfied is_new_toplevel=False on later writes
# (parent already existed) and the Write hook approved follow-on file
# operations into the bypass-created dir.
PATTERNS_ONE_TARGET = [
    # dd ... of=<path> — the destination is NOT positional, so no last-arg
    # pattern can reach it (). Bounded to one command segment so a
    # later `of=` on the far side of a `;` cannot be attributed to this dd.
    (r'\bdd\s+[^;&|\n]*?\bof=(["\']?)(' + PATH_CHARS + r'+)\1',                 2),
    # >  <path> or >> <path> or >| <path>   (file redirect, leading whitespace
    # required so 1>/2>/&> don't match). `>|` is bash's force-clobber form and
    # is a plain write — the `\|?` is the whole fix for it ().
    (r'(?<=\s)>>?\|?\s*(["\']?)(' + PATH_CHARS + r'+)\1',                       2),
]

# Source-extraction patterns (): a REMOVAL or MOVE leaves its SOURCE
# behind, so a Bash rm/mv/git-mv of a world tree file moves bytes the store
# copy never sees. These return SOURCE paths (group 1), not destinations, and
# feed a separate ADVISORY (never a deny — a local rm/mv is fine; the goal
# says so). Each is bounded like the destination patterns: the verb is its own
# token (not a `-rm.sh` suffix), flags are eaten by FLAG_TOKENS, and the
# capture is one PATH_CHARS token so shell metacharacters end it.
_SOURCE_PATTERNS = [
    # rm [-flags] <src> ... — every positional token after the flags is a source.
    (r'\brm\s+' + FLAG_TOKENS + r'(.+?)(?=$|[;&|\n])', 'rm'),
    # mv [-flags] <src> <dst> — the source is the FIRST positional token.
    (r'\bmv\s+' + FLAG_TOKENS + r'(["\']?)(' + PATH_CHARS + r'+)\1(?=\s)', 'mv'),
    # git mv [-flags] <src> <dst> — same first-positional shape.
    (r'\bgit\s+mv\s+' + FLAG_TOKENS + r'(["\']?)(' + PATH_CHARS + r'+)\1(?=\s)', 'git-mv'),
]
_SOURCE_TAIL_RE = {verb: re.compile(pat) for pat, verb in _SOURCE_PATTERNS}

# Multi-arg verbs — every positional arg after the flag block is a target.
# Match each verb instance and let the caller iterate over the trailing
# token stream (split on whitespace) so `mkdir A B C` checks A, B, and C.
MULTI_ARG_VERBS = ('mkdir', 'touch', 'tee')
_MULTI_ARG_TAIL_RE = {
    verb: re.compile(r'\b' + verb + r'\s+' + FLAG_TOKENS + r'(.+?)(?=$|[;&|\n])')
    for verb in MULTI_ARG_VERBS
}
_PATH_TOKEN_RE = re.compile(r'^' + PATH_CHARS + r'+$')
# What stands in quotes belongs to one word, also with a space in it, and so does what follows it without one: cut there,
# `mkdir "/a/My Drive/world/x"` was refused for /a/My, and `mkdir "$W"/x` would be for /x.
_WORD_RE = re.compile(r'(?:"[^"]*"|\'[^\']*\'|[^\s"\'])+')

# Heredoc opener: `<<DELIM`, `<<-DELIM`, `<<'DELIM'`, `<<"DELIM"`. Group 1 is
# the delimiter with quotes stripped by the alternation.
# `(?<!<)` + `(?!<)` exclude the HERESTRING `<<<`. Without them the regex still
# matches at the SECOND `<` of `<<<` (consuming chars 2-3), so `cat <<< "hello"`
# read as a heredoc opened by the delimiter `hello`. Found by fresh-eyes probe
# F-2 (); see the terminator-exists guard in strip_heredoc_bodies for
# the other half of the same defect class.
_HEREDOC_OPEN_RE = re.compile(
    r'(?<!<)<<-?(?!<)\s*(?:"([^"]+)"|\'([^\']+)\'|([A-Za-z_][A-Za-z0-9_]*))')


def strip_heredoc_bodies(cmd):
    """Return `cmd` with every heredoc BODY removed, opener lines preserved.

    The extractor's regexes are written for COMMAND text. A heredoc body is
    DATA — JSON payloads piped into `*-add.sh`, inline Python source, prose in
    a reasoning-bank entry. Scanning it produces phantom targets: measured
    2026-07-26 over 11,554 real Bash calls (g-115-3338), EVERY out-of-root
    candidate that survived the allowlist came from a heredoc body, e.g. an
    rb-entry's prose yielding ('touch', '/') — a refusal keyed on the
    filesystem root.

    The opener LINE is kept, because the real sink lives there
    (`cat > /path/f <<'EOF'`); only the lines after it, up to the terminator,
    are dropped. This is the shell-command instance of the two-layer prose
    filter in the `prose-filter-pattern` tree node (rb-349: fix at source,
    not by loosening the regex).

    Fail-open: any error returns the original command unchanged.
    """
    try:
        if '<<' not in cmd:
            return cmd
        lines = cmd.split('\n')
        # TERMINATOR-EXISTS GUARD (fresh-eyes probe F-1, ). `<<` is
        # also bash/python/C LEFT-SHIFT, and `1 << n` matches the opener regex
        # with delimiter `n`. Before this guard, `py -3 -c 'x = 1 << n'` on line
        # 1 silently swallowed EVERY later line — so a following
        # `mkdir -p /opt/not-a-root/x` extracted no target and sailed past the
        # refusal (measured: targets [] vs [('mkdir', ...)] for the identical
        # command without the shift). A real heredoc ALWAYS has its delimiter on
        # a line of its own; a left-shift operand essentially never does. So a
        # candidate delimiter is honored only when such a line exists. This is
        # the false-NEGATIVE direction rb-401 mandates re-checking when a
        # static-scan regex is tightened — the same bypass class as the four
        # 2026-05-21 fresh-eyes findings this hook already guards.
        standalone = {ln.strip() for ln in lines}
        out = []
        pending = []          # delimiters opened on the current line
        terminator = None
        for line in lines:
            if terminator is not None:
                if line.strip() == terminator:
                    terminator = pending.pop(0) if pending else None
                continue
            out.append(line)
            found = [m.group(1) or m.group(2) or m.group(3)
                     for m in _HEREDOC_OPEN_RE.finditer(line)
                     if (m.group(1) or m.group(2) or m.group(3)) in standalone]
            if found:
                terminator = found[0]
                pending = found[1:]
        return '\n'.join(out)
    except Exception:
        return cmd


# A quoted span that is an argument to a payload-emitting verb. `echo`/`printf`
# never write a file themselves — their redirect target sits OUTSIDE the quotes
# — so the span's CONTENTS are always data, never a write target.
_PAYLOAD_SPAN_RE = re.compile(
    r"\b(?:echo|printf)\s+(?:-[a-zA-Z]+\s+)*(?:'([^']*)'|\"((?:[^\"\\]|\\.)*)\")")


def strip_payload_spans(cmd):
    """Blank the CONTENTS of quoted payloads passed to `echo`/`printf`.

    Sibling of strip_heredoc_bodies for the single-line case. The dominant
    framework idiom is `echo '<json>' | some-script.sh` — board posts,
    goal records, reasoning-bank entries. When that JSON happens to quote a
    path (`"... write to /opt/elsewhere/x ..."`) the extractor reads it as a
    redirect target and the out-of-root branch refuses an ordinary write of a
    DATA payload.

    Not hypothetical and not caught by the corpus: across 16,830 historical
    Bash calls this fired zero times, because none of them were commands ABOUT
    out-of-root paths — then it fired on the FIRST live wrapper probe of this
    very feature (g-115-3338). A corpus can only bound the false-positive
    classes it happens to contain; a live probe found the one it did not.

    Narrow on purpose: only `echo`/`printf` arguments are blanked, so a quoted
    redirect target (`echo hi > '/opt/GitHub/Ayoai/f.txt'`) is untouched — it
    sits outside the span. Fail-open: any error returns the command unchanged.
    """
    try:
        if "'" not in cmd and '"' not in cmd:
            return cmd

        def _blank(m):
            # Blank by SPAN OFFSET, not str.replace: the payload's first
            # occurrence inside the matched text can be in the VERB, not the
            # quotes. `echo 'o'` blanked the 'o' of "echo" and left the payload
            # intact ("ech  'o'"); `printf 'p'` corrupted "printf". Harmless
            # today (a 1-2 char payload is never a path token) but wrong, and
            # the offsets are exact. Fresh-eyes probe F-3, .
            grp = 1 if m.group(1) is not None else 2
            start, end = m.span(grp)
            if start < 0 or end <= start:
                return m.group(0)
            off = m.start()
            text = m.group(0)
            return text[:start - off] + " " * (end - start) + text[end - off:]

        return _PAYLOAD_SPAN_RE.sub(_blank, cmd)
    except Exception:
        return cmd


# Verbs that EXECUTE their quoted argument on THIS machine. Their argument is
# command text, so it must be rescanned rather than skipped. Everything else
# receiving a quoted argument (remote-exec wrappers like efs-ssh.sh/ssh, and
# ordinary tools taking prose like `git commit -m` or `--summary "..."`) is
# either not-local or not-executed, so its quoted span is DATA. ()
# BOTH halves of this pattern are load-bearing, and a looser first draft
# re-enabled the very FP class this allowlist exists beside (found by the
# same-iteration fresh-eyes review of ):
#   * the shell name must be its OWN token, not a filename suffix. `\bsh\b`
#     matches the `sh` in `efs-ssh.sh` (the `.` before it IS a word boundary),
#     so a remote-exec wrapper re-entered the allowlist.
#   * the flag must be a genuine SHORT option cluster containing `c` (-c, -lc,
#     -ec). `-[a-z]*c[a-z]*` alone also matches LONG flags — `--exec`,
#     `--check`, `--cached`, `--category` — so `wrapper.sh --exec "..."` and
#     even `retrieve.sh --category "..."` were rescanned as local command text.
# Measured before the fix: 1,544 of 48,731 corpus calls (3.2%) matched without
# being a bare shell -c, and `retrieve.sh --category "...mkdir /opt/x..."` —
# the pre-apply consultation shape code-review-protocol.md step 4 MANDATES —
# was denied outright.
_LOCAL_EXEC_RE = re.compile(
    r"""(?<![\w.\-])(?:bash|sh|zsh|dash)"""   # shell as its own token, not `.sh`/`-ssh`
    r"""(?:\s+-[a-z]+)*?"""                   # optional preceding short-flag clusters
    r"""\s+-[a-z]*c[a-z]*"""                  # the -c cluster (single dash ONLY)
    r"""\s+("(?:[^"]*)"|'(?:[^']*)')"""       # its quoted argument
)


def quoted_spans(cmd):
    """Offsets of every quoted region and comment: [(start, end), ...]. Never raises.

    Read the way the shell reads quotes. Outside quotes a backslash escapes the
    next character, so the \\' of the '\\'' idiom (how shlex.quote and a shell
    helper quote an apostrophe) is a literal quote and opens nothing. Inside
    double quotes a backslash escapes the next character too; inside single
    quotes nothing is special until the closing quote. The regex this replaced
    paired quotes without the escapes, so one escaped quote flipped the parity
    of the rest of the command: a redirect inside quoted text read as real
    (rb-102024) and a real redirect after a bare \\' read as quoted text. An
    unclosed quote opens no span, as before.

    A `#` that starts a word outside quotes opens a comment, which runs to the
    end of its line: an apostrophe in it is no quote (g-378-17900).
    """
    try:
        spans, i, n = [], 0, len(cmd)
        while i < n:
            ch = cmd[i]
            if ch == "\\":
                i += 2  # escaped: the next character opens nothing
            elif ch == "'":
                j = cmd.find("'", i + 1)
                if j < 0:
                    break
                spans.append((i, j + 1))
                i = j + 1
            elif ch == '"':
                j = i + 1
                while j < n and cmd[j] != '"':
                    j += 2 if cmd[j] == "\\" else 1  # \" inside stays inside
                if j >= n:
                    break
                spans.append((i, j + 1))
                i = j + 1
            elif ch == "#" and (i == 0 or cmd[i - 1] in " \t\n;&|()"):
                j = cmd.find("\n", i)
                j = n if j < 0 else j
                spans.append((i, j))
                i = j
            else:
                i += 1
        return spans
    except Exception:
        return []


def _in_span(pos, spans):
    return any(s <= pos < e for s, e in spans)


def _span_context(pos, cmd, spans):
    """How THIS machine's shell treats the text at `pos` ().

    None when `pos` is unquoted. "data" inside a quoted argument, which the
    shell hands to a program without running it: always inside single quotes,
    and inside double quotes too, except "substitution" inside a `$( )` or
    backtick opened within them, which the shell runs before the program
    starts. That exception is the `"$(bash -c '...')"` idiom; the local-exec
    loop in extract_targets says why it matters.
    """
    for s, e in spans:
        if s <= pos < e:
            if cmd[s] == "'":
                return "data"
            opened, backtick, i = [], False, s + 1
            while i < pos:
                ch = cmd[i]
                if ch == "`":
                    backtick = not backtick
                elif ch == "$" and cmd[i + 1:i + 2] == "(":
                    opened.append("$")
                    i += 1
                elif ch == "(":
                    opened.append("(")
                elif ch == ")" and opened:
                    opened.pop()
                i += 1
            return "substitution" if backtick or "$" in opened else "data"
    return None


# CLIs whose argv runs INSIDE a container (). Matched anywhere
# outside quotes, not only at command position. guard-6850 asks for command
# position so that a DETECTOR does not miss wrapped invocations; this predicate
# can only SUPPRESS matches, so its failure directions are reversed. A missed
# prefix leaves the old deny. A spurious one can hide only words that follow it
# in the same simple command, and those are arguments to whatever runs there.
# Add a CLI (incus, podman, kubectl) only when a real call appears, and measure
# it: the corpus this was built against held no unquoted container exec at all.
_CONTAINER_EXEC_RE = re.compile(r"(?<![\w.\-])(?:lxc|docker)\s+exec(?=\s)")


def _simple_command_end(cmd, i, spans):
    """Where the simple command that holds offset `i` ends.

    The end is the first unquoted `;`, `&`, `|`, `)`, backtick or newline, or
    the start of a `$(`, `<(` or `>(` substitution, whose text this machine's
    shell runs itself. An `&` or `|` inside a redirect operator (`2>&1`, `&>`,
    `>|`) does not end it, nor does an escaped character (a backslash-newline is
    a line continuation), and quoted spans are stepped over whole.
    """
    span_end, n = dict(spans), len(cmd)
    while i < n:
        if i in span_end:
            i = span_end[i]
            continue
        ch, prev = cmd[i], cmd[i - 1]
        nxt = cmd[i + 1] if i + 1 < n else ""
        if ch == "\\":
            i += 2
            continue
        if (ch in "\n;)`" or (ch == "|" and prev != ">")
                or (ch == "&" and prev not in "<>" and nxt != ">")):
            break
        if ch == "(" and prev in "$<>":
            return i - 1
        i += 1
    return min(i, n)


def container_exec_regions(cmd, spans):
    """[(start, end)] of the argv each `lxc exec` / `docker exec` hands to its
    container, from the end of the prefix to the end of that simple command.

    A prefix inside a quoted span opens no region: at this depth that text is
    data, and a local shell's quoted argument gets its own regions when it is
    rescanned.
    """
    return [(m.end(), _simple_command_end(cmd, m.end(), spans))
            for m in _CONTAINER_EXEC_RE.finditer(cmd)
            if not _in_span(m.start(), spans)]


# cp / mv / install, as its own word (`/bin/cp` too, `java -cp` not).
_COPY_VERB_RE = re.compile(r"(?<![\w.\-])(cp|mv|install)(?=\s)")
# Their options whose value may be the next word (GNU coreutils), -t apart.
_COPY_VALUE_SHORT = {"cp": "S", "mv": "S", "install": "Sgmo"}
_COPY_VALUE_LONG = ("--suffix", "--group", "--mode", "--owner", "--strip-program")


def _copy_words(cmd, start, spans):
    """The words that follow a cp / mv / install verb, as the shell splits them,
    without its redirects. [] when they cannot be read."""
    end = _simple_command_end(cmd, start, spans)
    if cmd[end:end + 1] in ("$", "<", ">", "`"):
        return []                      # a substitution supplies more operands
    lex = shlex.shlex(cmd[start:end].replace("\\\n", ""), posix=True,
                      punctuation_chars=True)
    lex.whitespace_split, lex.commenters = True, ""
    words, redirect = [], False
    try:
        for tok in lex:
            if redirect:
                redirect = False       # what the redirect reads or writes
            elif tok and not tok.strip("<>&|"):
                redirect = True
                if words and words[-1].isdigit():
                    words.pop()        # the 2 of `2>`
            elif tok == ";":
                break                  # the end of a `find -exec`
            else:
                words.append(tok)
    except ValueError:
        return []
    return words


def _copy_targets(cmd, spans, remote):
    """[(verb, path), ...]: what each cp / mv / install outside quotes writes to.

    That is the value of -t / --target-directory when it is given, every operand
    of `install -d`, else the last of two or more operands. The regexes this
    replaced (g-378-17900) could not read a quoted operand: `cp 'A' 'B'` named
    no target, and `cp -p 'A' 'B'` named the SOURCE.

    Fails open, as _sed_inplace_targets does: a destination whose value is not in
    the text (an expansion, a glob) gives nothing, never the operand before it.
    """
    out = []
    for m in _COPY_VERB_RE.finditer(cmd):
        if _in_span(m.start(), spans) or _in_span(m.start(), remote):
            continue
        verb = m.group(1)
        words = iter(_copy_words(cmd, m.end(), spans))
        operands, directory, make_dirs = [], None, False
        for word in words:
            if word == "--":
                operands.extend(words)
            elif word.startswith("--"):
                name, eq, value = word.partition("=")
                if name == "--target-directory":
                    directory = value if eq else next(words, "")
                elif name in _COPY_VALUE_LONG and not eq:
                    next(words, "")
                make_dirs |= name == "--directory"
            elif word.startswith("-") and word != "-":
                for i, opt in enumerate(word[1:], 2):
                    if opt == "t" or opt in _COPY_VALUE_SHORT[verb]:
                        value = word[i:] or next(words, "")
                        directory = value if opt == "t" else directory
                        break
                    make_dirs |= verb == "install" and opt == "d"
            else:
                operands.append(word)
        if directory is not None:
            operands = [directory]
        elif not make_dirs:
            operands = operands[1:][-1:]
        out.extend((verb, p) for p in operands if _PATH_TOKEN_RE.match(p))
    return out


# `sed -i` target extraction (). Deliberately NOT a regex. The target
# is a positional arg that FOLLOWS an expression which routinely contains
# slashes, spaces, quotes and even `;`, so every regex candidate measured
# against the 60,507-call corpus leaked expression fragments as paths
# ('role-ish', 'timer/On', 'is/carries', and a bare '/'). shlex already knows
# where the quoting ends, which is the entire difficulty of this form.
_SED_SEP = {';', '&&', '||', '|', '&', ';;'}
_SED_IN_PLACE_RE = re.compile(r'^-(?=[a-zA-Z]*i)[a-zA-Z]*(?:\..*)?$|^--in-place')


def _sed_inplace_targets(cmd, spans):
    """Return [('sed-i', path), ...] for every `sed -i` write in cmd.

    Fails OPEN (returns []) on anything unparseable: a missed write is merely
    the pre-existing state, whereas an invented target is a false DENIAL of a
    command that was never doing anything wrong.
    """
    # A newline separates commands in bash, but only OUTSIDE a quoted span (an
    # expression may legally contain one). shlex treats '\n' as ordinary
    # whitespace, so without this substitution the walker runs past the sed
    # invocation into the following line and captures later commands as
    # "files" — measured on the corpus, that denied /usr/bin/grep.
    flat = ''.join(' ; ' if (ch == '\n' and not _in_span(i, spans)) else ch
                   for i, ch in enumerate(cmd))
    try:
        toks = shlex.split(flat, posix=True)
    except ValueError:
        return []
    out = []
    i = 0
    while i < len(toks):
        if toks[i] != 'sed':
            i += 1
            continue
        i += 1
        inplace = False
        expr_seen = False
        files = []
        while i < len(toks) and toks[i] not in _SED_SEP:
            tok = toks[i]
            if tok == '--':
                i += 1
                while i < len(toks) and toks[i] not in _SED_SEP:
                    files.append(toks[i])
                    i += 1
                break
            if tok.startswith('-') and len(tok) > 1:
                if _SED_IN_PLACE_RE.match(tok):
                    inplace = True
                if tok in ('-e', '-f', '--expression', '--file'):
                    expr_seen = True   # script supplied by flag; no bare script
                    i += 2
                    continue
                if tok.startswith('-e') or tok.startswith('-f'):
                    expr_seen = True
                    i += 1
                    continue
                i += 1
                continue
            if not expr_seen:
                expr_seen = True       # first bare arg IS the script, not a file
                i += 1
                continue
            files.append(tok)
            i += 1
        if inplace:
            for f in files:
                if f and f not in ('/', '//') and _PATH_TOKEN_RE.match(f):
                    out.append(('sed-i', f))
    return out


def extract_targets(cmd, _depth=0):
    """Return (targets, sources): two lists of (verb, path) tuples extracted from
    the bash command. targets are write targets; sources are the SOURCE operands
    of rm / mv / git mv (g-115-13260), which feed only the world-source ADVISORY.
    Every caller unpacks both (hooks_eval._bash_targets_leave_the_root too).

    SPAN RULE (g-115-3349). A redirect OPERATOR or command VERB only counts
    when its offset lies OUTSIDE every quoted span. This kills two measured
    false-positive classes that shared one shape — `<verb> "<text with a
    path>"` — where the quoted text is DATA, not command text:
      * remote-exec wrapper args  (`efs-ssh.sh "mkdir -p /home/ec2-user/..."`)
      * quoted prose on any verb  (`--summary "...>>/tee -a..."`,
                                    `git commit -m "...>>/tee -a..."`)
    The redirect TARGET may still be quoted (`echo hi > '/opt/x'`) because the
    OPERATOR sits outside the span — that case keeps working and is pinned.

    The rule alone would be a false-NEGATIVE bypass, because `bash -c "mkdir
    /x"` has the identical shape yet DOES run locally (rb-401: tightening a
    static scan demands re-checking the other direction). Measured: 5 such
    forms. So local-exec verbs are allowlisted and their quoted argument is
    RESCANNED. A remote-exec denylist was rejected by measurement — it cannot
    reach the prose class at all, since neither iteration-close.sh nor git is
    an exec wrapper.

    Two bounds in the other direction (g-115-10588): the allowlist rescans
    only a shell that THIS machine's shell will start (_span_context), and
    the argv after `lxc exec` / `docker exec` is the container's command line
    (container_exec_regions).
    """
    cmd = strip_payload_spans(strip_heredoc_bodies(cmd))
    targets = []
    spans = quoted_spans(cmd)
    for s, e in spans:
        if cmd[s] == "#":              # a comment is not command text either
            cmd = cmd[:s] + " " * (e - s) + cmd[e:]
    # A container's own command line (see container_exec_regions). No verb in
    # it writes on this machine. A redirect in it still does, because this
    # machine's shell performs the redirect, so redirects are the one match
    # still honoured there.
    remote = container_exec_regions(cmd, spans)

    # Local-exec allowlist: rescan the quoted argument as command text. Bounded
    # recursion — a nested `bash -c "bash -c ..."` is legitimate but must not
    # loop; depth 2 covers observed shapes and terminates unconditionally.
    # Only a shell this machine's shell will start is rescanned ().
    # Inside a quoted argument it is data for another program: in
    # `ssh host 'bash -lc "cp /a /b"'` the cp runs on the far host, and
    # rescanning it anyway turned the remote payload into a local write. The
    # exception is a `$( )` or backtick inside double quotes, which this
    # machine's shell runs first. That is the `"$(bash -c 'source ...')"`
    # idiom: 14 of the 16 in-span matches in one box's corpus (50,128
    # calls, 2026-09-24), each of which a bare in-span check would have
    # silently stopped rescanning.
    if _depth < 2:
        for m in _LOCAL_EXEC_RE.finditer(cmd):
            ctx = _span_context(m.start(), cmd, spans)
            if ctx == "data" or (ctx is None and _in_span(m.start(), remote)):
                continue
            # The whole shell word, unquoted, as the shell hands it to -c: a body
            # joined by the '\'' idiom, or holding \", is one argument, and its
            # first quoted segment alone missed what followed.
            try:
                lex = shlex.shlex(cmd[m.start(1):], posix=True, punctuation_chars=True)
                lex.whitespace_split, lex.commenters = True, ""
                inner = lex.get_token() or ""
            except ValueError:
                inner = m.group(1)[1:-1]
            if inner.strip():
                _inner_targets, _ = extract_targets(inner, _depth + 1)
                targets.extend(_inner_targets)

    # Multi-arg verbs (mkdir / touch / tee): scan every positional token after the flags.
    for verb in MULTI_ARG_VERBS:
        for m in _MULTI_ARG_TAIL_RE[verb].finditer(cmd):
            if _in_span(m.start(), spans) or _in_span(m.start(), remote):
                continue
            tail = m.group(1)
            for tok in _WORD_RE.findall(tail):
                tok = re.sub(r'"([^"]*)"|\'([^\']*)\'', lambda q: q.group(1) or q.group(2) or "", tok)
                if not tok or tok.startswith('-'):
                    continue
                if not _PATH_TOKEN_RE.match(re.sub(r"""[ '"]""", "_", tok)):
                    continue
                targets.append((verb, tok))
    targets.extend(_copy_targets(cmd, spans, remote))
    # Single-target patterns (dd of=, > redirect destination).
    for pattern, target_group in PATTERNS_ONE_TARGET:
        for m in re.finditer(pattern, cmd):
            # Span rule: the OPERATOR/VERB position decides, not the target's.
            # `echo hi > '/opt/x'` keeps working (the `>` is outside the quote);
            # `--summary "...>>/tee..."` does not (the `>>` is inside one).
            if _in_span(m.start(), spans):
                continue
            # In a container's command line only the redirect is local.
            if _in_span(m.start(), remote) and not m.group(0).startswith(">"):
                continue
            verb = "redirect" if m.group(0).startswith(">") else "dd"
            path = m.group(target_group)
            if path:
                targets.append((verb, path))

    # sed -i writes — a tokenizer walk, not a pattern; see _sed_inplace_targets.
    # It has no offsets, so a container's command line is blanked first. The
    # length is kept, so the span offsets still line up.
    sed_view = cmd
    if remote:
        sed_view = "".join(" " if _in_span(i, remote) else ch
                           for i, ch in enumerate(cmd))
    targets.extend(_sed_inplace_targets(sed_view, spans))

    # Source-extraction pass (): rm/mv/git-mv SOURCES. These are a
    # SEPARATE list, never merged into `targets`: a source is not a write
    # destination, so the deny branches must not see it, and merging would
    # change their verdicts. Only the world-source ADVISORY consumes this.
    sources = []
    for verb, pat_re in _SOURCE_TAIL_RE.items():
        for m in pat_re.finditer(cmd):
            if _in_span(m.start(), spans) or _in_span(m.start(), remote):
                continue
            if verb == 'rm':
                for tok in m.group(1).split():
                    tok = tok.strip('"\'')
                    if not tok or tok.startswith('-'):
                        continue
                    if not _PATH_TOKEN_RE.match(tok):
                        continue
                    sources.append(('rm', tok))
            else:
                path = m.group(2)
                if path:
                    sources.append((verb, path))
    return targets, sources


def _judge(data, env):
    """The verdict for one payload; evaluate() turns an error into None."""
    tool_name = data.get("tool_name", "") or ""
    if tool_name != "Bash":
        return PASS_RESULT

    tool_input = data.get("tool_input") or {}
    cmd = tool_input.get("command", "") if isinstance(tool_input, dict) else ""
    if not cmd or not isinstance(cmd, str):
        return PASS_RESULT

    # Fast filter: skip commands that can't possibly create files.
    # MUST list every verb extract_targets can extract, or that verb's support
    # is unreachable in production while its unit-level extraction tests pass
    # (; guard-3448 — a gate is only as broad as its entry points).
    # `\s>` already admits the `>|` clobber form, so it needs no entry here.
    # `rm`/`git mv` added 2026-12-19 (): they feed the world-source
    # ADVISORY below, so a plain `rm <world-path>` must not short-circuit here.
    if not re.search(r'(mkdir|touch|tee|cp|mv|sed|install|\bdd\b|\brm\b|\bgit\s+mv\b|\s>)', cmd):
        return PASS_RESULT

    # --- Harness-scratchpad deny () --------------------------------
    # Placed HERE, above PROJECT_ROOT / agent / conf resolution, for the same
    # reason the Write-side branch sits above them: a scratchpad target is
    # categorically out of bounds, so the deny must fire even in an unbound
    # session, and every check below fails open when no agent resolves.
    #
    # ORDER MATTERS. Until 2026-11-09 branch 3 below EXEMPTED /tmp + /var/tmp,
    # so a scratchpad redirect was not merely unreached, it was AFFIRMATIVELY
    # APPROVED by an exemption whose own comment justified itself by saying
    # CLAUDE.md sanctions the scratchpad (no-scratchpad.md overrode that on
    # 2026-08-21). Branch 3 now refuses system temp too, but only for a bound
    # agent with local-paths.conf; running this check first is what keeps the
    # scratchpad refused in an unbound session as well.
    #
    # Reuses extract_targets — the WRITE-INTENT set (redirect / tee / cp / mv
    # destinations, mkdir / touch operands, sed -i, heredoc sinks), already
    # quote- and heredoc-aware. That is load-bearing rather than convenient: the
    # harness itself writes background-task output under the scratchpad and
    # tells the model to read it, so a check keyed on the mere PRESENCE of a
    # scratchpad path would refuse ordinary `cat`/`tail` of a task log. Only
    # write targets are denied.
    #
    # MITIGATION, NOT A GUARANTEE, and the rule text says so: command-string
    # scanning cannot see through variable indirection, `cd` + a relative
    # write, base64, or a path a script body builds internally. What justifies
    # it is measurement — the naive `> /tmp/claude-N/...` redirect was 100% of
    # the 47 observed violations, so this shape catches every one on record.
    try:
        _sp_targets, _ = extract_targets(cmd)
    except Exception:
        _sp_targets = []          # fail-open: an unparseable command approves
    _sid = data.get("session_id", "") or ""
    for _verb, _target in _sp_targets:
        if is_harness_scratchpad(_target):
            return deny_result(scratchpad_deny_reason(f"Bash ({_verb})", _target,
                                                      scratch_home_for(_sid, env=env)))
        # One temp home (user directive 2026-11-09): the retired session-scratch
        # homes are refused here too, unbound included, naming the same file in
        # the one home. Same predicate and wording as the Write/Edit hook.
        _redirect = retired_scratch_redirect(_target, _sid)
        if _redirect:
            return deny_result(one_home_deny_reason(f"Bash ({_verb})", _target, _redirect,
                                                    "retired"))

    project_root = env.get("PROJECT_ROOT", "")
    if not project_root:
        return PASS_RESULT
    pr_norm = norm_path(project_root)
    if not pr_norm:
        return PASS_RESULT

    # Resolve bound agent
    sid = data.get("session_id", "") or ""
    agent = env.get("MIND_AGENT", "") or ""
    if not agent and sid:
        try:
            from _resolve_agent_from_sid import resolve as _resolve_agent
            agent = _resolve_agent(sid, Path(project_root)) or ""
        except Exception:
            agent = ""
    if not agent:
        return PASS_RESULT

    # Read paths conf for WORLD/META
    conf_path = os.path.join(_resolve_agent_dir(project_root, agent),
                              "local-paths.conf")
    conf_present = os.path.isfile(conf_path)
    paths = read_paths_conf(conf_path) if conf_present else {}

    # --- Stray repo-root world/|meta/ advisory (2026-08-28 incident) ---
    # A literal PROJECT_ROOT/world (or /meta) that is NOT the configured root
    # is a cruft location NO write-time layer can prevent when the file is
    # created by a script body (a `py -3 patch.py` builds its paths
    # internally, invisible to command-text scanning and to the Write/Edit
    # hook alike). Detection is the closure: this hook fires before every
    # write-shaped Bash call, so one isdir here surfaces the stray within a
    # tool call or two of its creation regardless of the lane that made it.
    # Measured cost of the gap: the  SDLC charter sat at repo-root
    # world/ for ~7h, foundationally blocking the aspiration fleet-wide,
    # while every local read of it succeeded (own-cloud reads never consult
    # S3 for a path outside the cache). Advisory, not deny — the current
    # command is usually unrelated; the message names the migration. It
    # deliberately repeats on every matching call until the stray is gone.
    # Skips: a box whose conf legitimately points WORLD/META at the repo-root
    # dir (compared against the root in use), and conf-absent sessions
    # (cannot know the configured root — stay silent, fail-open).
    #
    # COLLECTED, not returned here: returning answers the call, and until
    # 2026-09-23 the advisory did exit the hook, so a stray dir switched off
    # every deny below for every Bash call.
    # Measured on a client box: client-mind has carried a stray world/ and meta/ since
    # 2026-09-04, and its agent got this advisory 38 times today while no Bash deny
    # could fire. _finish() returns what was collected; a deny still wins.
    advisories = []
    if conf_present:
        try:
            for _label, _sub in (("WORLD_PATH", "world"), ("META_PATH", "meta")):
                _stray = os.path.join(project_root, _sub)
                _root = _root_in_use(project_root, paths, _label, _sub)
                if os.path.isdir(_stray) and not is_under(norm_path(_root), norm_path(_stray)):
                    # : the lexical compare above reads a SYMLINK
                    # that resolves to the configured root as a stray (the
                    # vessel recipe links world -> knowledge, so the advisory
                    # fired on every write-shaped call and helped drive a
                    # StuckTracker STOP, ). isdir follows the link,
                    # norm_path does not: when the realpaths agree, the "stray"
                    # IS the configured root — stay silent, and also when that
                    # root is in it (world/main). normcase makes the
                    # comparison right on case-insensitive filesystems; it is a
                    # no-op on POSIX.
                    try:
                        _real = os.path.normcase(os.path.realpath(_stray))
                        if _root and (os.path.normcase(os.path.realpath(_root)) + os.sep).startswith(_real + os.sep):
                            continue
                    except OSError:
                        pass
                    # Never one that another agent's conf names: it is that agent's memory, in
                    # use or not. validate-paths.sh says at each session start what to do.
                    if _named_by_an_agent(project_root, _stray):
                        continue
                    # A conf with full paths in a project that was moved, a drive that is not there. Files are
                    # copied only into a memory, and none of another memory's.
                    if _is_a_memory(_stray) or not (_root and _is_a_memory(_root)):
                        advisories.append(
                            f"[stray-root-advisory] No agent reads '{_sub}/' in the project's folder, and it "
                            f"can be the agents' memory. The {_label} is:\n"
                            f"  {_root or '(unset)'}\n"
                            f"So it looks when the project's folder was moved or got another name, or when a "
                            f"drive is not there now. Leave it where it is, and run "
                            f"`bash core/scripts/validate-paths.sh`: it says what to do."
                        )
                        continue
                    advisories.append(
                        f"[stray-root-advisory] A literal '{_sub}/' directory "
                        f"exists at the repo root:\n  {_stray}\n"
                        f"It is NOT the {_label} — the configured root is:\n"
                        f"  {_root or '(unset)'}\n"
                        f"If it is a folder of the project's own, with nothing of a Mind in it, leave it alone. "
                        f"Else anything in it is invisible to the authoritative "
                        f"store, the fleet, and git (2026-08-28: the asp-370 "
                        f"SDLC charter sat there ~7h, blocking the aspiration "
                        f"fleet-wide while local reads kept succeeding).\n"
                        f"Fix NOW: copy the files that the configured root lacks into "
                        f"it (own-cloud: fenced storage_backend.mirror_put, or "
                        f"the relevant store script), verify with "
                        f"read_authoritative_bytes, and tell the user which of "
                        f"the others differ. Then put the stray directory away "
                        f"and keep it, for it can be all that an agent has "
                        f"learned. {_put_away(project_root, _sub)}\n"
                        f"This advisory repeats as long as it is here."
                    )
        except Exception:
            pass

    def _finish():
        """The approve answer, carrying any collected advisories. Every approve
        return below the stray check goes through here, so the stray advisory
        still fires on every write-shaped call, as it did when it exited early."""
        if advisories:
            return advisory_result("\n\n".join(advisories))
        return PASS_RESULT

    # Allowed roots — the SAME list path-resolution-hook.py builds, from the
    # SAME helper, so the two tool surfaces cannot answer "is this path in
    # bounds?" differently. Includes each AGENT_WRITE_PATH entry (multi-root,
    # ';'-separated), which is what keeps product-repo writes usable here.
    allowed_roots = compute_allowed_roots(project_root, paths)

    agent_dir_norm = norm_path(_resolve_agent_dir(project_root, agent))
    wp_norm = norm_path(paths.get("WORLD_PATH") or "")
    mp_norm = norm_path(paths.get("META_PATH") or "")

    # Build governed-root list (label, normalized_path)
    governed = []
    if agent_dir_norm:
        governed.append(("bound agent dir", agent_dir_norm))
    if wp_norm:
        governed.append(("WORLD_PATH", wp_norm))
    if mp_norm:
        governed.append(("META_PATH", mp_norm))
    if not governed:
        return _finish()

    # Extract candidate targets
    targets, sources = extract_targets(cmd)
    if not targets and not sources:
        return _finish()

    # Check each target. A cross-agent write () is only RECORDED here and
    # advised after the loop, so a deny for any target in the same command wins.
    cross_hit = None
    for verb, raw_path in targets:
        # Resolve to absolute candidate path.
        # The Windows drive-prefix test REQUIRES an alphabetic first character.
        # A bare `raw_path[1] == ":"` also matched ordinary Python/shell
        # comparisons that leak in as redirect captures — `if count > 0:`
        # yields the token `0:`, which then read as an absolute drive path.
        # Measured 2026-07-26 (): 3 of 4 surviving out-of-root
        # candidates over 11,554 real Bash calls were this exact `0:` shape.
        # Harmless while the only check is is_new_toplevel (a bogus drive is
        # under no governed root), but it becomes a live refusal the moment an
        # out-of-root branch is added — the direction rb-401 warns to re-check
        # when tightening a static-scan regex.
        if os.path.isabs(raw_path) or (
            len(raw_path) >= 2 and raw_path[1] == ":" and raw_path[0].isalpha()
        ):
            abs_path = raw_path
        elif raw_path.startswith("/"):
            abs_path = raw_path
        else:
            # Relative — treat as relative to PROJECT_ROOT (the dominant Bash cwd).
            # Only consider relative paths that START with `agents/`, `world/`,
            # or `meta/` — these are the shapes that could land cruft in
            # governed roots. Everything else: skip (false-positive risk).
            lead = raw_path.split("/", 1)[0] if "/" in raw_path else raw_path
            if lead not in ("agents", "world", "meta"):
                continue
            abs_path = os.path.join(project_root, raw_path)

        target_norm = norm_path(abs_path)
        if not target_norm:
            continue

        # Same predicate and wording as the Write/Edit hook (_path_roots.py).
        if cross_hit is None and AGENTS_PARENT_DIR and agent_dir_norm:
            other = cross_agent_owner(target_norm, agent_dir_norm)
            if other:
                cross_hit = (verb, raw_path, other)

        for label, root in governed:
            if is_under(target_norm, root) and is_new_toplevel(target_norm, root):
                # Compute the offending new top-level for the deny message
                rel = target_norm[len(root) + 1:]
                new_seg = rel.split("/", 1)[0] if "/" in rel else rel
                reason = (
                    f"Path-resolution hook (L1-Bash) blocked Bash command:\n"
                    f"  verb: {verb}\n"
                    f"  target: {raw_path}\n"
                    f"This would create a new top-level entry under "
                    f"{label} ({root}):\n"
                    f"  new top-level: {new_seg}/\n\n"
                    f"New top-level entries under governed roots require "
                    f"explicit approval. The Write/Edit hook (path-resolution-"
                    f"hook.py) blocks this for Write tool calls; this is the "
                    f"Bash sibling closing the same gap.\n\n"
                    f"Options:\n"
                    f"  (a) Place under an EXISTING top-level dir within the "
                    f"governed root.\n"
                    f"  (b) Ask the user where the new entry should live; once "
                    f"the dir exists this command will succeed on retry.\n"
                    f"  (c) For ephemeral files, use "
                    f"{scratch_home(agent, sid)} (session scratch, the one "
                    f"temp home) or agents/{agent}/temp/ (working files that "
                    f"drain).\n"
                    f"See: .claude/rules/path-resolution.md "
                    f"\"L1 Cruft Prevention\" section."
                )
                return deny_result(reason)

        # --- Block: write target is absolute AND outside all allowed roots ---
        # Tool-surface parity with path-resolution-hook.py's closing branch
        # (). Without this, the identical write was refused on the
        # Edit surface and approved on the Bash surface minutes later.
        #
        # Scoped to WRITE INTENT only. An Edit is a write by definition, so a
        # path-shaped refusal there has no false-positive surface; shell
        # commands are mostly READS, so a refusal keyed on the mere presence
        # of an outside path would refuse nearly all of them. `targets` is
        # already the write-intent set (redirect / tee / cp / mv DESTINATIONS,
        # mkdir / touch operands, and heredoc sinks via the opener-line
        # redirect), so the refusal applies to that set alone. rm/mv/git-mv
        # SOURCES are extracted separately () and never reach this
        # branch — they feed only the world-source ADVISORY.
        #
        # Conf-missing fail-open, mirroring the Edit side: without
        # local-paths.conf only PROJECT_ROOT is known, and an external target
        # cannot be validated against unknown WORLD/META roots.
        if not conf_present or not allowed_roots:
            continue
        if not os.path.isabs(target_norm) and not (
            len(target_norm) >= 2 and target_norm[1] == ":"
        ):
            continue
        if is_write_exempt_sink(target_norm):
            continue
        if any(is_under(target_norm, root) for _, root in allowed_roots):
            continue
        # One temp home (user directive 2026-11-09): system temp is refused like
        # any other out-of-root target, but with the exact path to write to
        # instead. After the allowed-roots test, so a root that itself lives in
        # system temp (a test fixture's tmp dir) still approves.
        if is_system_temp(target_norm):
            return deny_result(one_home_deny_reason(f"Bash ({verb})", raw_path,
                                                    scratch_home(agent, sid), "system-temp"))
        # DENY — restored by  after the two false-positive classes
        # that forced the advisory downgrade were bounded by the span rule in
        # extract_targets() (see its docstring for the design and the rejected
        # alternative).
        #
        # HOW THE RESTORE WAS EARNED, since a previous restore was NOT:
        # this branch originally shipped as a hard deny on a 0.000% measurement
        # taken over a SUBSET (11,559 calls / 2 transcripts). A wider replay
        # (48,348 / 4) then found 0.062% and two live FP classes that broke
        # documented capabilities — the remote-exec wrapper argument and quoted
        # prose on a non-echo verb. That is the guard-1557 lesson: a clean rate
        # bounds only the FP classes the corpus CONTAINS.
        #
        # So the restore required BOTH directions measured, not one:
        #   FP  full corpus, ALL 4 transcripts, 48,646 calls -> residual EMPTY,
        #       with a positive control proving the instrument still flags
        #       genuine writes (a bare zero is what misled the first restore).
        #   FN  five local-exec forms (`bash -c`, `sh -c`, `env ... bash -c`,
        #       `bash -lc`, quoted-redirect) verified STILL flagged, because a
        #       span rule alone would have approved every one of them (rb-401).
        # Harness: core/scripts/bash-hook-corpus-replay.py — durable, defaults
        # to ALL transcripts; re-run it before touching this branch again.
        # Contract: core/scripts/tests/test_bash_path_hook_out_of_root.py holds
        # both floors, including test_local_exec_quoted_write_must_stay_flagged,
        # which must keep passing. Do NOT relax it to make a span change pass.
        reason = (
            f"[l1-bash-path] DENY: write target outside all configured roots\n"
            f"  verb: {verb}\n"
            f"  write target: {raw_path}\n"
            f"{chr(10).join(f'  {label} = {root}' for label, root in allowed_roots)}\n"
            f"The Write/Edit hook REFUSES this same target. If this is a real "
            f"local write, redirect it under a configured root — session scratch "
            f"goes to {scratch_home(agent, sid)}, working files to "
            f"agents/{agent}/temp/. Device sinks (/dev, /proc) are exempt. For a "
            f"product repo, add the root to "
            f"AGENT_WRITE_PATH in <agent>/local-paths.conf (user-authorized).\n"
            f"If this is command TEXT rather than a local write (a remote-exec "
            f"wrapper argument, or prose in a quoted flag), it should already be "
            f"approved by the quoted-span rule — if it is not, that is a bug "
            f"worth reporting, not a reason to weaken the branch.\n"
            f"See: .claude/rules/path-resolution.md.\n"
        )
        return deny_result(reason)

    if cross_hit:
        verb, raw_path, other = cross_hit
        advisories.append(cross_agent_advisory(
            f"Bash ({verb})", raw_path, agent, other, sid, agent_dir_norm))

    # --- World-source ADVISORY () --------------------------------
    # A Bash rm / mv / git mv whose SOURCE resolves under WORLD_PATH leaves the
    # store copy behind: the store is the authoritative fleet surface, and a
    # local delete or move never reaches it (guard-7748's delete record is the
    # thing that makes a delete stick fleet-wide). VERIFIED 2026-10-23: no hook
    # or gate named world-delete or world-move for an rm/mv; bash-path-
    # resolution-hook parsed mv only for cruft DESTINATIONS. This is the
    # missing notice — ADVISORY, never a deny (a local rm/mv is fine; the goal
    # text says so), riding the same collected-advisory lane as the stray-root
    # and cross-agent notices so a deny elsewhere in the same command still
    # wins.
    if wp_norm and sources:
        _world_src = []
        for _verb, _src in sources:
            _abs = _src if os.path.isabs(_src) else os.path.join(project_root, _src)
            _src_norm = norm_path(_abs)
            if _src_norm and is_under(_src_norm, wp_norm):
                _world_src.append((_verb, _src))
        if _world_src:
            _listing = "\n".join(
                f"  {_verb}: {_src}" for _verb, _src in _world_src)
            advisories.append(
                f"[world-source-advisory] A Bash rm/mv/git-mv here names a "
                f"source under the WORLD tree:\n{_listing}\n"
                f"A local rm/mv leaves the STORE COPY behind — the fleet's "
                f"authoritative surface still holds the old bytes. Use "
                f"`bash core/scripts/world-delete.sh <path>` to delete "
                f"(archive + record + RECEIPT, so the delete sticks fleet-wide) "
                f"or `bash core/scripts/world-move.sh` to move. This is an "
                f"advisory, not a block: a local rm/mv is still allowed.\n"
            )
    return _finish()


def evaluate(payload, env):
    """The hook's answer for one payload under `env`, as hook_helpers describes.

    PROJECT_ROOT and MIND_AGENT come from `env`. The temp-dir checks use this
    process's temp dir and the verdict reads the local filesystem, so a second
    caller must run on the box that makes the write.
    """
    try:
        return _judge(payload, env)
    except Exception:
        return None  # catch-all fail-open: the hook approves


def main():
    finish(evaluate(stdin_json_or_approve(), os.environ))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # Catch-all fail-open
        pass
    sys.exit(0)
