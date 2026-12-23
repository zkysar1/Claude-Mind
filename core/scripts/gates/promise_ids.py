"""promise_ids.py — find a closure's promise of a follow-up goal or a board ask, and the id beside it ().

THE DEFECT. g-391-340 closed on 2026-12-19 with all three outcomes MET while the page it delivered said the build
goal for two of its readings was "not filed yet; the ask is on the board", and its close note said "(not filed; ask
on the board)". Neither the goal nor the post existed; the goal was filed by hand at 21:13Z that evening (g-391-345,
msg-20261219-211355-bravo-1031). The residual-work gate passed that note: its follow-up marker is singular, "not
filed" and "ask on the board" are not markers, and "filed" inside "not filed" read as carrier vocabulary beside a
live goal id. A real filing has an id (guard-3824); this module finds the promise and the id that should back it.

THE PREDICATE. Two kinds of phrase, read after quoted spans are blanked (a quoted phrase is a mention, so a
correction that quotes the old wording is not read):
  filing  "not filed yet", "not yet filed", "is/are to be filed", "will be filed": a goal is promised. Backed by a
          goal id or a board post id.
  ask     "the ask is on the board", "ask on the board", "asked on the coordination board": a post is claimed.
          Backed only by a board post id: a goal id beside it names something else (in g-391-340's note the id
          beside the ask was another follow-up's).
The id must sit in the same sentence as the phrase and within WINDOW characters of it. A sentence ends at ".", "!" or
"?" followed by a space and anything but a lowercase letter, and never runs past its block. A block is a line plus
the lines that continue it: a line that does not open a list item, a table row, a heading, a quote, a fence, an
OUTCOME row or an [appended:] marker, after a line that does not end a sentence. So a hard-wrapped "depends on" with
the id on the next line is one sentence, list item 3 does not borrow item 2's id, and an id quoted one sentence
earlier on the same OUTCOME row does not back the phrase (it did in g-391-340's note, where a board post id cited
for a hash sat 97 characters before "ask on the board"). A phrase with "relayed" just before it in its sentence is a
worker's relay (worker-goal-filing.md, case B: the reducer files it, so there is no id to cite); it is returned
marked relayed and its ids are not looked up.

WHAT IT CANNOT TELL. An id beside the phrase is taken as its carrier, so a prerequisite named there ("not yet filed,
depends on" a goal) reads as backed (guard-7753). On that shape the module under-reports and never over-reports.

MEASURED before it shipped (/measure-predicate-fp, 2026-12-20). Over the outcome notes of 970 completed goals the
phrases fire on 1 note (0.10%), g-391-340's own: an ask with no post id, genuine. Over the 306,234 non-blank lines
of the 3,249 live knowledge-tree pages the bare phrases fire on 6 lines, 2 of them not promises (a quoted correction
and a relay: false-positive ratio 2 of 6, so the phrase alone needed narrowing); the mask and the relay rule drop
those 2, 3 of the other 4 have an id in the same sentence, and the 1 left, reported with no id, is genuine (0.0003%,
no false positive). "filed as" was measured and left out: 66 fires, 13 with no id within 160 characters, about 8 of
those 13 narration (a goal describing itself, an outside issue number, an id further away, a decline).

LOOKUPS. evaluate() looks a cited id up only when a promise cites one: a goal id through the caller's goal-resolve
reader (an evicted id is a finished goal, guard-5278), a board post id against the caller's board read. It reports
what each lookup found and decides nothing: an id this world's store does not hold may be an agent-queue goal or a
peer deployment's post, and an empty lookup is not proof the id never existed (rb-10504). It writes nothing.
"""
from __future__ import annotations

import re
from typing import Callable, Dict, List, Optional, Tuple

from gates.residual_work import _mask_quoted_spans
from goal_id_patterns import GOAL_ID_EMBEDDED

FILING_RE = re.compile(
    r"\b(?:not\s+filed\s+yet|not\s+yet\s+filed|(?:is|are)\s+to\s+be\s+filed|will\s+be\s+filed)\b", re.IGNORECASE)
ASK_RE = re.compile(
    r"\b(?:(?:the\s+)?asks?\s+(?:is|are)\s+on\s+the\s+(?:coordination\s+)?board"
    r"|(?:the\s+)?ask\s+on\s+the\s+(?:coordination\s+)?board"
    r"|asked\s+on\s+(?:the\s+)?(?:coordination|board))\b", re.IGNORECASE)
# The board id grammar of board-citation-check.py (BOARD_ID), whose reader the caller passes as board_ids.
BOARD_ID_RE = re.compile(r"msg-\d{8}-\d{6}-[A-Za-z0-9_]+(?:-[A-Za-z0-9_]+)*?-\d+")
RELAY_RE = re.compile(r"\brelay(?:ed|s)?\b", re.IGNORECASE)
WINDOW = 160        # characters between a phrase and the id that backs it
RELAY_WINDOW = 80   # characters before a phrase in which "relayed" marks a case-B relay
_BLOCK_START_RE = re.compile(r"^\s*(?:[-*+]\s|\d+[.)]\s|#|\||>|```|OUTCOME\b|\[appended:)")
_SENTENCE_END = (".", "!", "?", ":", ";", ")", "|", "]")
_SENTENCE_BREAK_RE = re.compile(r"[.!?]\s+(?=[^a-z\s])")


def _blocks(text: str) -> List[Tuple[int, int]]:
    """(start, end) offsets of each block: a line and the lines that continue it."""
    spans: List[Tuple[int, int]] = []
    pos, prev = 0, None
    for line in text.split("\n"):
        end = pos + len(line)
        if (prev is None or not line.strip() or not prev.strip() or _BLOCK_START_RE.match(line)
                or prev.rstrip().endswith(_SENTENCE_END)):
            spans.append((pos, end))
        else:
            spans[-1] = (spans[-1][0], end)
        prev, pos = line, end + 1
    return spans


def _sentence(masked: str, block: Tuple[int, int], phrase: Tuple[int, int]) -> Tuple[int, int]:
    """(start, end) of the sentence inside block that holds phrase."""
    s0, s1 = block
    for br in _SENTENCE_BREAK_RE.finditer(masked, block[0], block[1]):
        if br.end() <= phrase[0]:
            s0 = br.end()
        elif br.start() >= phrase[1]:
            s1 = br.start() + 1
            break
    return s0, s1


def _gap(a: Tuple[int, int], b: Tuple[int, int]) -> int:
    """Characters between two spans; 0 when they touch or overlap."""
    return max(0, b[0] - a[1], a[0] - b[1])


def find_promises(text: str) -> List[dict]:
    """Every filing or ask phrase in text, with the ids that back it.

    -> [{"line": 1-based line, "kind": "filing" | "ask", "phrase": the words matched, "ids": the ids of its kind
         within WINDOW in its sentence, "relayed": True when "relayed" stands just before it}], in line order."""
    masked = _mask_quoted_spans(text)
    blocks = _blocks(text)
    found: List[dict] = []
    for kind, rx in (("filing", FILING_RE), ("ask", ASK_RE)):
        id_res = (GOAL_ID_EMBEDDED, BOARD_ID_RE) if kind == "filing" else (BOARD_ID_RE,)
        for m in rx.finditer(masked):
            s0, s1 = _sentence(masked, next((s, e) for s, e in blocks if s <= m.start() <= e), m.span())
            ids: List[str] = []
            for id_re in id_res:
                for i in id_re.finditer(text, s0, s1):
                    if _gap(i.span(), m.span()) <= WINDOW and i.group(0) not in ids:
                        ids.append(i.group(0))
            found.append({"line": text.count("\n", 0, m.start()) + 1, "kind": kind, "phrase": m.group(0),
                          "ids": ids, "relayed": bool(RELAY_RE.search(masked, max(s0, m.start() - RELAY_WINDOW),
                                                                       m.start()))})
    return sorted(found, key=lambda p: (p["line"], p["kind"]))


def evaluate(sources: List[Tuple[str, str]], *, resolve_goal: Callable[[str], Optional[str]],
             board_ids: Callable[[], Optional[set]]) -> List[dict]:
    """Every promise in each (label, text) source, with the ids it cites looked up.

    resolve_goal(goal_id) -> a goal-resolve disposition ("live", "archived", "evicted", "unknown"), or None when it
    was not read. board_ids() -> the post ids on this world's board, or None when the board was not read; it is
    called at most once, and only when a promise cites a board post id.

    -> the find_promises entries, each with "source" (its label) and "found": {id: True when the store holds it,
       False when it does not, None when it was not read}. A relay's ids are not looked up."""
    out: List[dict] = []
    goals: Dict[str, Optional[str]] = {}
    board: List[Optional[set]] = []
    for label, text in sources:
        for p in find_promises(text):
            found: Dict[str, Optional[bool]] = {}
            for pid in ([] if p["relayed"] else p["ids"]):
                if pid.startswith("msg-"):
                    if not board:
                        board.append(board_ids())
                    found[pid] = (pid in board[0]) if board[0] else None
                else:
                    if pid not in goals:
                        goals[pid] = resolve_goal(pid)
                    found[pid] = None if goals[pid] is None else goals[pid] != "unknown"
            out.append({**p, "source": label, "found": found})
    return out
