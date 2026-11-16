"""Owner-reply-filed marker — the join between an owner's reply and the goals it answers ().

WHAT THIS IS FOR
----------------
The owner answers a digest by replying to the email. The drain
(`relay-inbox-directives`) files that reply as a directive goal, and nothing
tied the directive to the goals the digest had listed: on 2026-11-09 three
question goals kept waiting on the owner after the owner had answered, the next
digest listed them again 11 h later, and the census read "no owner reply" (g-115-14776).

The join (g-115-14776) is a POINTER NOTE the drain appends to each goal the reply's quoted
digest names, ending in a sentinel line the append helper writes
(`goal-field-append.sh`, marker `owner-reply-filed-<directive-id>`):

    [appended:owner-reply-filed-g-115-14658]

This module is the ONE place that knows that line's shape and what it means.
The drain's helper WRITES it (`owner_reply_join.py`); the 72h escalation digest,
the daily completion digest and the pending-question reader READ it. Two
correct-looking copies of one shape diverge in their MATCHING semantics, not
their inputs (guard-4015 / guard-2275), so every consumer imports this module.

WHAT THE MARKER DOES AND DOES NOT MEAN
--------------------------------------
It means: an owner reply that quotes this goal is filed as directive <id>, so
the owner-facing digests stop asking again. It does NOT close, complete or
unassign anything (guard-5063: inbound mail FILES goals and never CLOSES one).
The goal stays open, the census still sees it (as answered, owing only its
close), and an agent closes it after working from the reply.

WHY A WHOLE LINE AND NOT A SUBSTRING
------------------------------------
`goal-field-append.py` treats its sentinel as a whole line of the field, never
a substring (g-375-132: a sentinel QUOTED inside a sentence is text, not a
landed write). A reader that accepted a substring would honour a note that only
MENTIONS the marker, which is the silent-miss direction of guard-4015. The
shape is pinned against that writer by `test_owner_reply_filed.py`.

FAIL-SAFE DIRECTION
-------------------
Every failure here returns "no reply filed", and "no reply filed" means the
goal IS listed. A missing line, a malformed directive id, a non-string note, a
rotated-out note, an import failure in a consumer: all of them fail toward
TELLING the owner, never toward silence.

Daemon safety: pure functions, no I/O, no env reads, no globals mutated.
"""
from __future__ import annotations

import re
from typing import Any

#: The bare marker token the writer passes to `goal-field-append.sh`, which wraps
#: it as `[appended:<marker>]`. Passing the wrapped form is refused by that script.
MARKER_PREFIX = "owner-reply-filed-"

_GOAL_ID = r"g-\d+-\d+"

# One whole line, nothing else on it. The directive id must be a goal-id shape:
# a bare `[appended:owner-reply-filed-yes]` names no record anyone can open.
_SENTINEL_LINE = re.compile(r"^\[appended:" + re.escape(MARKER_PREFIX) + r"(" + _GOAL_ID + r")\]$")
_DIRECTIVE_ID = re.compile(r"^" + _GOAL_ID + r"$")

# How a digest LISTS a goal, as it reads after the reply client's own quote marker is
# removed: a NUMBERED ITEM whose id is wrapped, or opens the item. A bare id inside a
# sentence is a mention (the same item names other goals in passing), never a listing.
#   72h escalation digest   `1. []`                  (user-blocker-escalation-check.py)
#   daily completion digest `1. **** NEW title`      (completion_digest.py, needs list)
#   digest written by hand  `1. HIGH, from alpha, open 7.8 days (): ...`, the items
#                           running inline inside hard-wrapped paragraphs. The 2026-11-09 reply
#                           answered one of these, and a reader that knew only the two composer
#                           shapes above named nothing from it.
# Only column-0 quoted lines are read. A digest indents each goal's own title and description
# under `   > `, so text a goal merely CONTAINS never joins a paragraph of items.
_ITEM_ID = re.compile(
    r"\[\s*(" + _GOAL_ID + r")\s*\]|\(\s*(" + _GOAL_ID + r")\s*\)|\*\*(" + _GOAL_ID + r")\*\*"
    r"|^\s*(" + _GOAL_ID + r")\b")
_ORDINAL = re.compile(r"(\d{1,2})[.)]\s+")
_ANY_ID = re.compile(r"\b(" + _GOAL_ID + r")\b")
#: How far into an item its own id may sit. A longer lead-in is a sentence that cites a goal.
_ITEM_HEAD = 140


def marker_for(directive_id: str) -> str:
    """The bare marker token for `directive_id`; raises ValueError on a non-goal-id."""
    if not isinstance(directive_id, str) or not _DIRECTIVE_ID.match(directive_id):
        raise ValueError("directive id must be a goal id (g-NNN-NNN), got %r" % (directive_id,))
    return MARKER_PREFIX + directive_id


def sentinel_for(directive_id: str) -> str:
    """The exact sentinel line `goal-field-append.sh` writes for `directive_id`."""
    return "[appended:%s]" % marker_for(directive_id)


def owner_reply_ref(goal: Any) -> str | None:
    """The directive id when `goal` carries an owner-reply pointer, else None.

    The LAST sentinel wins when several replies were filed against one goal.
    Anything that is not a goal dict with a text `progress_note` returns None
    rather than raising (g-115-14776): this runs inside fail-open digest sweeps.
    """
    if not isinstance(goal, dict):
        return None
    note = goal.get("progress_note")
    if not isinstance(note, str) or not note:
        return None
    ref = None
    for line in note.split("\n"):
        m = _SENTINEL_LINE.match(line.rstrip())
        if m:
            ref = m.group(1)
    return ref


def is_owner_reply_filed(goal: Any) -> bool:
    """True iff `goal` carries a well-formed owner-reply pointer."""
    return owner_reply_ref(goal) is not None


def _unquote(line: str) -> str | None:
    """`line` with its reply-client quote markers removed, or None if it is not quoted.

    Each `>` is removed with ONE optional following space and no more, so the
    indented `   > ` the digest puts in front of a goal's own text survives as
    leading whitespace and fails the column-0 row test.
    """
    s = line.lstrip()
    if not s.startswith(">"):
        return None
    while s.startswith(">"):
        s = s[1:]
        if s.startswith(" "):
            s = s[1:]
    return s


def _quoted_lines(text: str) -> list[str]:
    """The quoted lines of `text` with their quote markers removed; a blank quoted line is ""."""
    out = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        body = _unquote(raw)
        if body is not None:
            out.append(body.rstrip())
    return out


def _paragraphs(text: str) -> list[str]:
    """Runs of consecutive column-0 quoted lines, each joined with newlines.

    A blank quoted line, an unquoted line and an INDENTED quoted line all end a run, so a
    goal's own indented text never joins the items around it.
    """
    paras: list[str] = []
    cur: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        body = _unquote(raw)
        if body is None or not body.strip() or body[0] in " \t":
            if cur:
                paras.append("\n".join(cur))
                cur = []
            continue
        cur.append(body.rstrip())
    if cur:
        paras.append("\n".join(cur))
    return paras


def _item_marks(para: str) -> list[tuple[int, int]]:
    """(start, end) of each numbered-item marker in `para`.

    A marker is a one- or two-digit number, `.` or `)`, and a space, at the start of a line or
    right after sentence-ending punctuation. A number that merely ends a clause ("under 18.
    Whatever...") has a word in front of it and is not a marker.
    """
    marks = []
    for m in _ORDINAL.finditer(para):
        s = m.start()
        prev = para[s - 1] if s else "\n"
        before = para[s - 2] if s >= 2 else "\n"
        if s == 0 or prev == "\n" or (prev.isspace() and before in ".!?:)]"):
            marks.append((s, m.end()))
    return marks


def named_goal_ids(text: str) -> list[str]:
    """Goal ids the quoted digest in `text` LISTS as numbered items, first-seen order, deduped.

    `text` is the UNSTRIPPED reply body: the cleaned slice drops exactly the
    quoted history this reads (guard-2488). Only quoted lines count, and only a numbered item's
    own id (wrapped, or opening the item): an id in the owner's new words, inside a quoted goal
    description, or cited in passing by an item, names a goal the digest never asked about.
    """
    if not isinstance(text, str):
        return []
    seen: list[str] = []
    for para in _paragraphs(text):
        marks = _item_marks(para)
        for i, (_, end) in enumerate(marks):
            stop = marks[i + 1][0] if i + 1 < len(marks) else len(para)
            m = _ITEM_ID.search(para[end:min(stop, end + _ITEM_HEAD)])
            if m:
                gid = next(g for g in m.groups() if g)
                if gid not in seen:
                    seen.append(gid)
    return seen


def quoted_goal_ids(text: str) -> list[str]:
    """Every goal id that appears in ANY quoted line of `text`, first-seen order, deduped.

    For a REPORT, never for a write: an id here may be a listing in a shape `named_goal_ids`
    does not read, or only a goal an item cites in passing. The difference between the two is
    what keeps a digest format the join cannot read from passing as a clean no-op.
    """
    if not isinstance(text, str):
        return []
    seen: list[str] = []
    for body in _quoted_lines(text):
        for gid in _ANY_ID.findall(body):
            if gid not in seen:
                seen.append(gid)
    return seen
