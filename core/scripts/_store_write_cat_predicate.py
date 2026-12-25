#!/usr/bin/env python3
"""Shared predicate for the store-write-cat enforcement triad -- THE SINGLE SOURCE OF TRUTH.

Refuse $(cat FILE) passed to a store-mutating wrapper unless the same command asserts FILE with test -s and a grep for one plain word (guard-2455)

Imported by BOTH store-write-cat-gate.py (Layer A, write-time) and store-write-cat-audit.py
(Layer C, detective). Do NOT inline this logic in either caller: the two layers
drifting apart is the specific defect this split prevents -- a gate and its
detective that disagree will each report the corpus clean for a different
half of it.

Filed under g-115-4790.
"""

from __future__ import annotations

import re
import unicodedata

try:
    # A heredoc body is DATA, not a command: notes written via `cat > f <<EOF` that
    # describe the shape must not fire. One implementation, shared by the sibling
    # predicates; an interpreter-fed body is kept.
    from _embedded_block_predicate import _strip_heredoc_bodies
except Exception:  # pragma: no cover - fail open, never break the hook
    def _strip_heredoc_bodies(text):
        return text

OVERRIDE_TOKEN = "STORE_WRITE_CAT_OVERRIDE"

# Wrappers that MUTATE durable or shared state and take a value argument. Derived ()
# from `ls core/scripts/*.sh` filtered on write verbs, then kept only where the script writes a
# store record, a board post, a goal field or the working memory. The family x verb product
# below follows the repo's naming convention for store wrappers, so one added later under that
# convention is covered at once; it also yields names with no script on disk today, which are
# inert (a command cannot invoke a script that is not there). Pure session-signal writers,
# the *-gate.sh hooks and the *-record.sh telemetry hooks are NOT here: a stale argument to
# them corrupts nothing shared. test_store_write_cat_gate pins that a core subset of these
# names exists on disk; it does not pin the product.
_STORE_FAMILIES = (
    "aspirations", "agent-aspirations", "pipeline", "experience", "guardrails",
    "reasoning-bank", "journal", "pattern-signatures", "spark-questions",
    "anticipated-failures",
)
_STORE_VERBS = (
    "add-goal", "add", "update-goal", "update-field", "update", "meta-update",
    "file-goalset", "set-status", "record-outcome", "append",
)
STORE_WRITE_WRAPPERS = frozenset(
    {f"{fam}-{verb}.sh" for fam in _STORE_FAMILIES for verb in _STORE_VERBS}
    | {
        "goal-field-append.sh", "goal-deferred-outcome-append.sh", "goal-precondition-set.sh",
        "board-post.sh",
        "peer-board-post.sh", "cross-world-post.sh", "meta-set.sh", "wm-set.sh",
        "wm-append.sh", "verified-wm-set.sh", "mind-append.sh", "mind-set.sh",
        "mind-write.sh", "store-field-append.sh", "tree-update.sh",
        "tree-add-child-node.sh", "decision-rules-append.sh", "evolution-log-append.sh",
        "meta-log-append.sh", "pending-questions-add.sh", "team-belief-write.sh",
        "team-state-update.sh", "experience-meta-update.sh", "category-registry.sh",
        # : the 11 free-text writers a two-direction census (2026-12-19) found
        # posting a value to a non-read daemon endpoint while unlisted. Each takes a
        # free-text or JSON body, so a stale-payload $(cat FILE) reaches shared state.
        # The six enum/ID writers the same census matched (experience-retire, pipeline-move,
        # spark-questions-increment, team-state-in-flight, tree-propagate,
        # tree-reconcile-capabilities) are deliberately NOT here: their payload is an enum
        # or a numeric, so a stale cat carries no free-text value. They are pinned with a
        # reason in test_store_write_cat_census.py so a future edit cannot drop them silently.
        "aspirations-complete-intent.sh", "experience-archive-goal.sh",
        "experience-update-fields.sh", "journal-merge.sh", "meta-dead-ends.sh",
        "meta-experiment.sh", "meta-transfer.sh", "skill-evaluate.sh",
        "skill-relations.sh", "strategy-apply.sh", "wm-drain-goals.sh",
    }
)

# $(cat FILE), $(<FILE), `cat FILE`, with an optional quoted path.
_SUBST = re.compile(
    r"(?:\$\(\s*(?:cat\s+(?:--\s+)?|<\s*)|`\s*cat\s+)"
    r"(?P<q>[\"']?)(?P<f>[^\s\"'`)]+)(?P=q)\s*[)`]"
)
_CLAUSE_SPLIT = re.compile(r"\n|;|&&|\|\||\|")
_WRAPPER = re.compile(r"(?:^|[\s/\"'])(?P<n>[A-Za-z0-9][A-Za-z0-9_.-]*\.sh)\b")

_FIX = (
    "Assert the payload file in THIS command before the write (guard-2455): "
    "`test -s FILE || exit 1` AND `grep -q WORD FILE || exit 1`, WORD being one word only THIS "
    "content has. Type it without quotes: letters, digits and hyphens only, never a phrase of the text, "
    "because words of a text do not belong in a command. "
    "test -s alone passes on any stale file; the grep is the load-bearing half. "
    "Name the file per goal (g-<id>-<purpose>.txt), never newdesc.txt, and read the record back "
    "afterwards for that word. Prefer --value-file or stdin where the wrapper has them. "
    "Override (a command that only QUOTES this shape): include " + OVERRIDE_TOKEN + "."
)


# Every spelling of grep (egrep, fgrep, zgrep, ...), not pgrep. Only `grep` itself counts as the check.
_ANY_GREP = r"\b(?!pgrep\b)[a-z]{0,4}grep\b"
_SEPARATORS = ";&|\n"


def _is_word(w: str) -> bool:
    """One word of letters (of any script, with their combining marks and joiners), digits and hyphens:
    nothing in it means anything to a shell."""
    return w[:1].isalnum() and all(
        c.isalnum() or c in "-\u200c\u200d" or unicodedata.category(c).startswith("M") for c in w)


def _walk(s: str, one_command: bool) -> tuple[int, int, bool, int]:
    """Follow the quoting of shell text from its start. Returns (end, open_at, sep, stray_at): where the
    walk stopped (the first unquoted separator when one_command, else the end), where the quote still open
    there began, whether a separator stood inside quotes or after a backslash, and where an apostrophe
    first closed straight into a letter (it's). -1 stands for none."""
    quote, open_at, sep, stray_at, i = "", -1, False, -1, 0
    while i < len(s):
        c = s[i]
        if c == "\\" and quote != "'":
            i += 1
            sep = sep or (i < len(s) and s[i] in _SEPARATORS)
        elif quote:
            if c == quote:
                if c == "'" and stray_at < 0 and s[i + 1:i + 2].isalpha():
                    stray_at = i
                quote, open_at = "", -1
            else:
                sep = sep or c in _SEPARATORS
        elif c in "\"'":
            quote, open_at = c, i
        elif c == "#" and (i == 0 or s[i - 1] in " \t"):
            end = s.find("\n", i)
            i = len(s) if end < 0 else end
            continue
        elif one_command and c in _SEPARATORS:
            break
        i += 1
    return i, open_at, sep, stray_at


def _phrase_grep(head: str, start: int, end: int, file_pattern: str, line_open: dict) -> bool:
    """True when a phrase was typed into the grep at head[start:end] and it reaches the file: a separator
    inside quotes in a command that reads the file, or a stray quote mark with the file later on the
    line. The search for greps stops at a separator, so it sees neither."""
    if head[start - 1:start] == "-":
        return False  # an option such as --grep, not a command
    line_start = head.rfind("\n", 0, start) + 1
    line_end = head.find("\n", end)
    line_end = len(head) if line_end < 0 else line_end
    if line_start not in line_open:  # a line is walked once, however many greps it holds
        line_open[line_start] = _walk(head[line_start:line_end], False)[1]
    rest = head[end:line_end]  # the line, not the lines below it: a text written by this
    # command may say "grep" and hold an apostrophe later on it (, foxtrot)
    stop, _, sep, stray_at = _walk(rest, True)  # the grep's own command
    open_at = line_open[line_start] - (end - line_start)  # below 0: none, or opened before this grep
    hit = (sep and re.search(file_pattern, rest[:stop])) or any(
        at >= 0 and re.search(file_pattern, head[end + at:line_end]) for at in (stray_at, open_at))
    # asked last: the word grep inside a quoted text is not a command
    return bool(hit) and _walk(head[line_start:start], False)[1] < 0


def _asserted(text: str, before: int, f: str) -> bool | None:
    """True when text[:before] holds BOTH a size test and a grep for a check word on exactly file f.
    None when a grep of f, in any spelling, looks for more than a plain check word or is in a form not
    read here: a phrase of the text was typed into the command, where a quote mark in it would end the
    quotes."""
    head = text[:before]
    shell = _strip_heredoc_bodies(head + "\n\0")  # what a heredoc writes is a text, no command
    if shell.endswith("\0"):                      # else the write itself stands in it, with its check
        head = shell[:-1]
    q = r"[\"']?"
    fe = re.escape(f)
    # Not a longer name that ends in this one (old-x.txt is not x.txt); ./x.txt and -fx.txt still count.
    named = r"(?:(?<![\w.-])|(?<=\s-[a-zA-Z])|(?<=\s-[a-zA-Z]{2}))" + q + fe + q + r"(?![\w./-])"
    size = re.search(r"(?:\btest\s+(?:-s|-n)\s+|\[\[?\s+-s\s+)" + q + fe + q + r"(?![\w./-])", head)
    checks = re.search(r"\bgrep\b[^\n;&|]*?" + named, head)
    greps = re.findall(_ANY_GREP + r"[^\n;&|]*?" + named, head)
    line_open: dict = {}
    phrase = any(_phrase_grep(head, m.start(), m.end(), named, line_open) for m in re.finditer(_ANY_GREP, head))
    if not (size and (checks or phrase)):
        return False
    operand = q + fe + q + r"(?![\w./-])"
    words = [m.group("w") for m in re.finditer(
        # options; -m takes its number (-qm 1); -A, -B and -C are left alone, so their number is never the word
        _ANY_GREP + r"\s+(?P<options>(?:(?:-[a-zA-Z]*m\s+\d+|--(?:colou?r|max-count)=\w+|-(?![a-zA-Z]*[mABC]\s)[-\w]*)\s+)*)"
        r"(?P<w>'[^'\n]*'|\"[^\"\n]*\"|[^\s'\"<]+)\s+"
        # the file operand, or stdin from it; "alone" is set when no other operand follows
        r"(?P<via><\s*|--\s+)?" + operand + r"(?P<alone>(?=[ \t]*(?:$|[;&|\n)#]|\d*>)))?", head)
        # a form with a number, =value, -- or < takes no other operand: a grep of two files
        # passes when either one holds the word
        if m.group("alone") is not None
        or not (m.group("via") or re.search(r"\s\d|=", m.group("options")))]
    plain = (not phrase and len(words) == len(greps)
             and all(_is_word(re.sub(r"^(['\"])(.*)\1$", r"\2", w)) for w in words))
    return True if plain else None


def decide(payload_text: str) -> str | None:
    """Return a REASON to refuse, or None to allow.

    Refuse when one clause of the command passes $(cat FILE) / $(<FILE) to a wrapper in
    STORE_WRITE_WRAPPERS and the text BEFORE that clause lacks either half of the assertion
    on that same FILE: a `test -s` AND a `grep` of FILE (guard-2455), or when a grep of FILE looks
    for anything but one plain word. Same-command only:
    a PreToolUse gate has no cross-call state, so provenance across calls cannot be judged.
    Quoting the shape in a comment or a heredoc trips it too: the documented trade.
    """
    try:
        if not payload_text or "cat" not in payload_text and "$(<" not in payload_text:
            return None
        text = payload_text.replace("\\\n", " ")
        pos = 0
        for clause in _CLAUSE_SPLIT.split(text):
            start = text.find(clause, pos) if clause else pos
            pos = start + len(clause)
            if not clause:
                continue
            subs = list(_SUBST.finditer(clause))
            if not subs:
                continue
            wrappers = {m.group("n") for m in _WRAPPER.finditer(clause)} & STORE_WRITE_WRAPPERS
            if not wrappers:
                continue
            for m in subs:
                f = m.group("f")
                asserted = _asserted(text, start, f)
                if asserted is None:
                    return (
                        f"REFUSED: the grep that checks {f} before {sorted(wrappers)[0]} looks for more than "
                        f"one plain word, or is in a form this gate cannot read: write `grep -q WORD {f}`. A "
                        "phrase of a text typed into a command can end its quotes, and the shell runs what "
                        "follows. " + _FIX
                    )
                if not asserted:
                    return (
                        f"REFUSED: $(cat {f}) is passed to {sorted(wrappers)[0]}, a wrapper that "
                        "writes shared state, with no assertion on that file earlier in this "
                        "command. If the producer of the file failed, cat reads a stale file and "
                        "the write lands with rc 0. " + _FIX
                    )
        return None
    except Exception:
        return None
