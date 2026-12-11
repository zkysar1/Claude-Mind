#!/usr/bin/env python3
"""_goal_wait_waits — the pure wait-naming predicate shared by 's legs.

A goal whose progress_note says it WAITS on another goal, but whose ``blocked_by``
never recorded that edge, reads READY to the selector. The stranded-claim sweep
then keeps releasing it (the holder parks the claim instead of encoding the wait,
rb-12760), and nothing in the loop notices the repetition. Measured on g-391-12
(2026-12-06, bravo owner-seat heartbeat): 3 claims and 2 releases in 24 h with
nothing done, the note naming waits on g-391-06 / g-391-07 that blocked_by lacked.

This module holds the ONE predicate both legs need, and the ONE builder of the
command that encodes an edge, so the sweep's repeat-release finding and the
write-path advisory cannot drift apart:

  * leg 1 (stranded-claim-sweep.py) names the waits a released goal's note lacks
    in its finding;
  * leg 2 (goal-field-append.py, aspirations-update-goal.sh) prints one ADVISORY
    line when an appended progress_note names a wait its blocked_by lacks.

SCOPE — advisory only. It never writes blocked_by and never refuses: a prose
match is fuzzy and freezing a goal on a wrong match is the worse error (the
goal's own words). Releasing live claims ACROSS boxes is a separate mechanism
owned by g-115-16995; do NOT fix that here.

Pure and total: no daemon, no store, no subprocess. The same input always gives
the same output, which is what lets a test assert on it directly.
"""
from __future__ import annotations

import json
import re
from typing import Any, List, Optional, Tuple

# A wait phrase arms a sentence; a goal id is a wait only when it appears in that
# sentence AFTER the phrase. `blocked on/by` is the dependency phrasing, `waits?
# on` / `waiting on/for` the hand-off phrasing the  note used. Bare
# `until` is NOT a phrase: measured over the live progress_note corpus (,
# 9,241 writes), 96 of the 112 shipped fires armed by it were narration ("expect
# red until g-X lands", "stale until g-Y closes"), and it was 112 of 208 fires.
WAIT_PHRASE_RE = re.compile(
    r"\b(?:waits?\s+on|waiting\s+on|waiting\s+for|held\s+until|"
    r"blocked\s+on|blocked\s+by)\b", re.IGNORECASE)
# A goal id anywhere in a sentence: g-NNN-NN (NNN up to 4 digits; the sequence has no
# upper bound, guard-1161) with the optional one-letter child suffix (-e).
# Without the suffix the match stops at the parent id and the advice would name the
# WRONG goal.
GOAL_ID_ANYWHERE_RE = re.compile(r"\bg-\d{1,4}-\d+(?:-[a-z])?\b")
# The words right before a phrase that turn it into a non-wait: "was waiting on",
# "is not blocked on", "no longer waits on", "isn't waiting on" (one word may sit
# between, as in "was still waiting on").
_NOT_A_WAIT_BEFORE_RE = re.compile(
    r"(?:\b(?:was|were|not|never)|n't|\bno\s+longer)\s+(?:\w+\s+)?$", re.IGNORECASE)
_WORD_RE = re.compile(r"[A-Za-z0-9_'-]+")
# An id further than this many words past the phrase is a mention, not the object
# of the wait: on the live corpus no genuine wait sat beyond 7 words and 9 fires did.
MAX_WORDS_PHRASE_TO_ID = 7


def find_named_waits(text: Any, blocked_by: Any,
                     self_id: Optional[str] = None) -> Tuple[List[str], List[str]]:
    """(waits, unrecorded): goal ids named after a wait phrase, and the subset
    NOT already in ``blocked_by``, each in order of first mention without
    duplicates. A wait phrase must precede the id in the same sentence (clause
    break = ``.;\\n``), so an id merely cited is not a wait. ``self_id`` is the
    goal the note sits on: a goal never waits on itself, and an edge to itself
    would freeze it, so that id is dropped.

    A phrase is skipped when it is not THIS goal waiting on the id: another goal's
    id earlier in the sentence is the subject ("g-X waits on g-Y"); "was", "not",
    "never", "n't" or "no longer" right before it denies or dates it; and "this"
    between phrase and id reverses it ("waits on this fix, g-Z"). An id more than
    ``MAX_WORDS_PHRASE_TO_ID`` words after the phrase, or after the previous id of
    a list, is a mention, not an object of the wait.
    Pure and total: ``None`` and non-str inputs give ``([], [])``."""
    waits: List[str] = []
    for sentence in re.split(r"[.;\n]", str(text or "")):
        ids = [(m.start(), m.group(0)) for m in GOAL_ID_ANYWHERE_RE.finditer(sentence)]
        for phrase in WAIT_PHRASE_RE.finditer(sentence):
            if (any(pos < phrase.start() and goal_id != self_id for pos, goal_id in ids)
                    or _NOT_A_WAIT_BEFORE_RE.search(sentence[:phrase.start()])):
                continue
            anchor = phrase.end()  # a list "g-A or g-B" is measured id to id, not from the phrase
            for pos, goal_id in ids:
                if pos < anchor:
                    continue
                between = sentence[anchor:pos]
                if (re.search(r"\bthis\b", between, re.IGNORECASE)
                        or len(_WORD_RE.findall(between)) > MAX_WORDS_PHRASE_TO_ID):
                    continue
                anchor = pos + len(goal_id)
                if goal_id != self_id and goal_id not in waits:
                    waits.append(goal_id)
    recorded = blocked_by if isinstance(blocked_by, (list, tuple)) else []
    return waits, [w for w in waits if w not in recorded]


def blocked_by_value(blocked_by: Any, unrecorded: List[str]) -> str:
    """The JSON list ``blocked_by`` must become to record ``unrecorded``: the ids
    it holds now, then the new ones, without duplicates. aspirations-update-goal.sh
    REPLACES the field, so the whole list travels and never only the new ids; an
    entry already there is kept whatever its type, so no existing edge is lost."""
    current = list(blocked_by) if isinstance(blocked_by, (list, tuple)) else []
    merged = current + [w for w in unrecorded if w not in current]
    return json.dumps(merged, separators=(",", ":"))


def encode_command(goal_id: str, source: str, blocked_by: Any, unrecorded: List[str]) -> str:
    """The exact command that records ``unrecorded`` in ``goal_id``'s blocked_by.
    The value is a JSON list: the wrapper reads a value that does not start with
    `[` or `{` as a plain string, which would store the ids as one text (rb-102517)."""
    return (f"bash core/scripts/aspirations-update-goal.sh --source {source} {goal_id} "
            f"blocked_by '{blocked_by_value(blocked_by, unrecorded)}'")


def advisory_line(goal_id: str, source: str, blocked_by: Any, unrecorded: List[str]) -> str:
    """The one ADVISORY line both write paths print for a progress_note that names
    waits its goal's blocked_by lacks."""
    return (f"ADVISORY [g-353-13660]: this progress_note names wait(s) {' '.join(unrecorded)} "
            f"that {goal_id}.blocked_by does not record. A goal that waits but reads "
            f"unblocked is re-offered and re-released (rb-12760). To encode the edge: "
            f"{encode_command(goal_id, source, blocked_by, unrecorded)}")
