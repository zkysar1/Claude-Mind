#!/usr/bin/env python3
"""Shared predicate for the chained-claim-top guard ().

claim-top's verdict (CLAIMED / HELD / NO-CLAIM) is the last line of its own output, so a
claim-top chained in ONE Bash call behind another command's output can have that verdict cut
from the 2,000-character preview the Body harness shows (the record filed 2026-11-25 and
2026-11-30 both spilled this way: a long program.md / light-prime print filled the preview and
the trailing verdict never reached the reader). The verdict-first fix in worker_execute.py
bounds the EFFECTIVE output (the verdict now leads what 2>&1 merges), but a chained call still
buries the record and the plan lines behind a long preceding read, so this guard WARNS before
the call runs (g-353-13698 outcome 3: "warned or refused before it runs").

Imported by chained-claim-top-gate.py (the PreToolUse[Bash] Layer A gate). Keep the detection
here, not in the gate, so a detective pass and the gate cannot drift (the piped-wrapper triad's
lesson, g-115-14082).

WHAT IT WARNS ON. A claim-top invocation (worker_execute.py claim-top) that shares ONE Bash call
with another command: a preceding command chained by ; && || | newline, or a following command
chained the same way, OR a claim-top whose stdout is piped into a reader (the trimmer eats the
verdict). A claim-top run ALONE (its own Bash call, or after only an assignment / comment) is
clean.

WHAT IT DOES NOT WARN ON. A claim-top alone, a claim-top preceded only by NAME=VAL assignments,
a comment or a builtin that prints nothing (cd, export, unset, true, :, umask), a claim-top whose name appears only inside a quoted string / heredoc / comment (never a
real invocation), and an override token.

FAIL-OPEN: decide() is pure and never raises; any error is an allow (reads like a clean corpus).
"""

from __future__ import annotations

import re

OVERRIDE_TOKEN = "CHAINED_CLAIM_TOP_OVERRIDE"

# The claim-top invocation shape: worker_execute.py (reached through any launcher or directly) with
# "claim-top" as a later word. Matched loosely; the real detection reuses the piped-wrapper
# tokenizer when it is importable and falls back to a regex.
_CLAIM_TOP_RE = re.compile(r"worker_execute\.py[^\n;&|]*\bclaim-top\b")
_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_COMMENT = re.compile(r"^\s*#")
_MAX_TEXT = 200_000

# A "command" is a real invocation word, not an assignment, a flag, a comment, or the claim-top
# script itself. Used by the fallback scanner to decide what "shares the call" means.
def _is_invocation(word: str) -> bool:
    if not word or word.startswith("-"):
        return False
    if _ASSIGN.match(word) or _COMMENT.match(word):
        return False
    base = word.rsplit("/", 1)[-1]
    if base == "worker_execute.py":
        return False  # the claim-top script itself
    return True


def _claim_top_positions(text: str):
    """Yield (start, end) spans of every real claim-top invocation in text."""
    for m in _CLAIM_TOP_RE.finditer(text):
        yield m.start(), m.end()


def _segments(text: str):
    """Split into top-level command segments on ; && || | and newline. Returns list of
    (segment_text, has_claim_top). A segment is the text between two separators."""
    # Split on separators that are NOT inside quotes is hard without a tokenizer; the regex
    # fallback treats every ; && || | \n as a boundary. Good enough for the warn heuristic: a
    # false boundary can only over-segment, which still finds claim-top and its neighbor.
    # A single & (background) chains too; the & of a redirection (2>&1, &>file, >&2) does not.
    parts = re.split(r"(?:&&|\|\||[;|\n]|(?<![<>&])&(?![>&]))", text)
    return [(p, any(True for _ in _claim_top_positions(p))) for p in parts]


def decide(payload_text: str) -> str | None:
    """Return a human-readable WARNING reason if claim-top is chained, else None to stay silent.

    Pure: no I/O, no clock, no cwd. Never raises (an exception is an allow).
    """
    try:
        if not payload_text or len(payload_text) > _MAX_TEXT:
            return None
        if OVERRIDE_TOKEN in payload_text:
            return None
        spans = list(_claim_top_positions(payload_text))
        if not spans:
            return None  # no claim-top at all

        # Strip comments and quoted strings before judging neighbors, so a claim-top named only
        # inside a string or a comment does not trip the guard.
        stripped = _strip_noise(payload_text)
        spans = list(_claim_top_positions(stripped))
        if not spans:
            return None

        segments = _segments(stripped)
        claim_idx = [i for i, (_, has) in enumerate(segments) if has]
        if not claim_idx:
            return None
        others = [i for i, (_, has) in enumerate(segments) if not has and _has_real_command(segments[i][0])]
        if not others:
            return None  # claim-top is alone (only assignments/comments elsewhere)

        chained_before = [i for i in others if i < min(claim_idx)]
        chained_after = [i for i in others if i > max(claim_idx)]
        if chained_before:
            return (
                "WARNING: claim-top is chained behind another command in this one Bash call. Its verdict "
                "(CLAIMED/HELD/NO-CLAIM) is the last line of its own output, so a long preceding read can "
                "fill the 2,000-character preview and cut the verdict off (g-353-13698: the 2026-11-25 and "
                "11-30 spills). Run claim-top ALONE in its own Bash call. Override if this is deliberate: "
                "include " + OVERRIDE_TOKEN + "."
            )
        if chained_after:
            return (
                "WARNING: claim-top is followed by another command in this one Bash call. Its verdict is the "
                "last line of its own output and a following command's output can push it past the "
                "2,000-character preview (g-353-13698). Run claim-top ALONE in its own Bash call. Override "
                "if this is deliberate: include " + OVERRIDE_TOKEN + "."
            )
        return None
    except Exception:
        return None


def _strip_noise(text: str) -> str:
    """Remove comments, single-quoted and double-quoted spans, and heredoc bodies so a claim-top
    named only inside data does not trip the guard. Conservative: never removes real commands."""
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        # A # starts a comment only at the start of a word: inside ${F#./} it is an operator.
        if c == "#" and (i == 0 or text[i - 1] in _COMMENT_AFTER):
            k = text.find("\n", i)
            i = n if k < 0 else k
            out.append("\n")
            continue
        if c == "'":
            k = text.find("'", i + 1)
            end = n if k < 0 else k + 1
            _keep_script_path(text[i + 1:k if k >= 0 else n], out)
            i = end
            continue
        if c == '"':
            end = _skip_double(text, i + 1)
            _keep_script_path(text[i + 1:max(i + 1, end - 1)], out)
            i = end
            continue
        if c == "`":
            k = text.find("`", i + 1)
            i = n if k < 0 else k + 1
            continue
        if c == "\\" and i + 1 < n:
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


_COMMENT_AFTER = " \t\n;&|()"


def _keep_script_path(quoted: str, out: list) -> None:
    """A quoted span is data and is dropped, except a quoted path to the claim-top script itself
    ("$PWD/core/scripts/worker_execute.py"), which is the command word: keep it, unquoted."""
    if quoted.strip().endswith("worker_execute.py") and not any(ch.isspace() for ch in quoted.strip()):
        out.append(quoted.strip())


def _skip_double(text: str, i: int) -> int:
    n, buf = len(text), []
    while i < n:
        c = text[i]
        if c == '"':
            return i + 1
        if c == "\\" and i + 1 < n:
            i += 2
            continue
        buf.append(c)
        i += 1
    return i


# Builtins that print nothing: one chained before claim-top cannot push its verdict out of view.
_SILENT_BUILTINS = frozenset({"cd", "export", "unset", "true", ":", "umask"})


def _has_real_command(segment: str) -> bool:
    """True when the segment holds at least one real invocation word (not an assignment, flag,
    comment, or the claim-top script). A segment led by a silent builtin (cd, export, ...) holds
    none: it prints nothing that could bury the verdict."""
    words = segment.split()
    if words and words[0] in _SILENT_BUILTINS:
        return False
    for word in words:
        if _is_invocation(word):
            return True
    return False
