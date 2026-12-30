"""Residual-work completion gate logic.

Refuses `status=completed` when the goal's outcome_note names work that was
NOT done and no open goal holds it. Canonical incident: g-335-1176 (2026-08-12)
completed as analyst scope with a full implementation spec written onto the
COMPLETED record, a terminal store nothing selects, and the implementation was
invisible until a fresh-eyes review filed g-335-1186 a day later.

IT REFUSES AND NEVER FILES. Until 2026-12-26 a refusal also filed a goal from
the sentence it had matched ("Layer D"). In the 72 h before that date it filed
29: 17 were dropped, 5 finished, and about 8 named work that was really left. A
word match cannot tell whether the rest is needed. The closer can, so REMEDY
asks the closer, and a leftover worth keeping is filed by hand. It parks, unless
the owner asked for the goal it is left of (gates.intake_route).

WHAT THE OWNER ASKED FOR IS NOT LEFT WITH A PARKED GOAL, which nobody is due to do.
When the goal being closed holds something the owner asked for
(_goal_source.owner_asked), path 1 below takes a committed goal only. And "deferred to
<goal>" and "carried by <goal>", the words the refusals here teach, say that a goal
holds the rest (HOLDER_RE): one named so may not be parked, even when the note holds
no marker or another goal lifts it, and only the audited override lets that sentence through.
Nor may one that an outcome it took over was re-deferred to; it may have been parked since.
hand_over marks the committed ones, so the same holds when they close. A holder named
in other words, in a note without a marker, is not seen: that is the closer's word, and
the way out for a goal that holds nothing of the ask. Measured 2026-12-27 on the 218
finished goals of the owner's then in the live store: they name a parked goal 29 times,
7 of those times for the rest of the ask, all 7 in these words and none of the other 22.

Where it runs: Step 8.55 in aspirations-state-update/SKILL.md + guard-3601 say
the same thing on trust; residual-work-gate.py looks early, before the domain
suite; the status write decides (cmd_update_goal / the daemon update-goal
endpoint), as gates.uncommitted_work and gates.completion_artifact do.

Accept paths (any ONE lifts the block, mirroring Step 8.55):
  1. outcome_note cites a goal id near carrier vocabulary AND that goal is open
     (closure_evidence.CARRIER_STATUSES: a parked one counts, but not for what
     the owner asked for) in the world queue or the agent queue: validated
     against queue state, never regex alone.
  1b. the goal being closed itself holds what another left open (origin_signal
     "residual:<parent>") and that parent is cited within CARRIER_WINDOW
     chars of the marker — the note is explaining its own provenance, not
     naming new undone work (g-115-8775). Queue-verified like path 1, hence
     ranked with it. Windowed, NOT clause-scoped: notes here are hard-wrapped
     and _split_sentences breaks on newlines, so a "clause" is a line.
  2. --override-residual "<justification>" (daemon header
     X-Mind-Override-Residual) — audited to
     `<world_dir>/residual-work-overrides.jsonl`.
  3. outcome_note records an explicit owner decline.
  4. the residual CLAUSE is a provenance disclaimer, not undone work —
     attribution language plus a concrete artifact reference (PR / sha) in
     the same sentence that tripped the marker (g-115-6980).

PRECEDENCE IS LOAD-BEARING, AND IT USED TO BE WRONG (g-115-6254). Paths 2 and
3 were swapped, and every path returned EARLY, so an owner-decline INFERRED
FROM PROSE pre-empted an override the caller had EXPLICITLY supplied. Measured
on g-350-233: the note contained "The gate's other exit, an owner decline, is
equally inaccurate — nothing is being declined" — prose ARGUING AGAINST that
exit — which `OWNER_DECLINE_RE` matches. The close was accepted on the exact
exit its own note rejected; `--override-residual` reported success while
`override_applied` stayed None; and the audit row the refusal message promises
was NEVER WRITTEN. That is strictly worse than a block-marker false positive:
a block refuses loudly, whereas an accept-path false positive lets the close
through AND drops the audit trail, so nothing anywhere records that a gate was
bypassed. An EXPLICIT signal must therefore always outrank an INFERRED one, and
an override that was passed is ALWAYS recorded and ALWAYS audited whichever path
would otherwise have applied.

The marker list is deliberately CONSERVATIVE (goal text, g-115-6099): a
false positive costs one educational refusal with a working escape named in
the message; a false negative costs stranded work nothing re-surfaces.

Public API:
    evaluate(goal_id, outcome_note, override, items, other_items,
             world_dir, agent_name) -> dict
    reason(result) -> str: what the note does that is refused, and
    remedy(result) -> str: what the closer does about it, one text each for every caller
    holding_statuses(goal) -> the statuses in which a goal holds what `goal` leaves
    hand_over(goal, items) -> lines: what an accepted close leaves with the goals that
             hold its rest

`items` is the queue being WRITTEN (the --source target); `other_items` is
THE OTHER QUEUE — world when the target is agent, agent when the target is
world. The parameter was called `agent_items` until g-115-6254 and BOTH
callers populated it unconditionally from the AGENT queue, so on a
`--source agent` close the two arguments were the SAME queue and the world
queue was never loaded at all. Every world carrier then read `live: false,
status: null`, indistinguishable from a genuinely dead carrier (measured on
g-001-80: three world-queue carriers, all `pending`, all reported dead). The
name is the fix as much as the population is: the old one read like "the other
queue" while being nothing of the kind, which is why two independent callers
made the identical mistake.

Output dict shape (evaluate):
    {
      "would_block": bool,
      "matched_markers": [str, ...],          # marker names, first-hit order
      "parked_holders": [str, ...],           # parked goals the owner's ask is left with
      "residual_clause": str | None,          # the sentence behind the refusal
      "carrier_refs_found": [{"goal_id": str, "live": bool, "status": str|None}],
      "own_provenance_found": bool,           # accept path 1b (marker-windowed)
      "owner_decline_found": bool,
      "provenance_found": bool,               # accept path 4 (clause-scoped)
      "goal_id": str,
      "override_applied": str | None,
      "skipped_reason": str | None,           # set when the scan never ran
    }

Daemon safety:
    - Reads no environment variables; every input is passed in.
    - No subprocess calls; pure regex + in-memory queue scans. evaluate's only
      side effect is the fail-open override-ledger append (same contract as
      gates.uncommitted_work / gates.completion_artifact); hand_over changes
      records in the `items` its caller holds the lock on, and writes nothing.
"""
from __future__ import annotations

import datetime as dt
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from _fileops import locked_append_jsonl  # type: ignore
from _goal_source import inherit_owner_ask, owner_asked  # type: ignore
from gates.closure_evidence import (  # type: ignore  # the table's grammar and the live set have one home
    CARRIER_ID_RE,
    CARRIER_STATUSES,
    COMMITTED_STATUSES,
    PARKED,
    ROW_RE,
    _ends_row,
    _row_lines,
    owed_deferral_pairs,
    parse_rows,
)
from gates.deferred_outcomes import FIELD as OWED, resolve_append  # type: ignore

_OVERRIDE = (" A false alarm? Pass --override-residual \"<why>\" (audited to "
             "residual-work-overrides.jsonl).")
REMEDY = (
    "Change that sentence and retry. Nothing more is needed? Say so (\"no follow-up needed\") or "
    "drop it; an OUTCOME row that says NOT MET still names a goal. An open goal holds it? Cite that "
    "goal (\"residual carried by g-NNN-NN\"). A parked one counts, but when this goal holds what the "
    "owner asked for, raise it to HIGH first, which commits it. Worth keeping and no goal holds it? "
    "File it first (origin_signal residual:<this goal>), then cite it. The owner declined it? Say "
    "that." + _OVERRIDE)


def reason(result: Dict[str, Any]) -> str:
    """What the closing note does that is refused. The daemon, its CLI twin and the early look
    (residual-work-gate.py) print this, the sentence (`residual_clause`) and remedy()."""
    if result["parked_holders"]:
        return (f"leaves what the owner asked for with {', '.join(result['parked_holders'])}, which is "
                f"parked, so nobody is due to do it")
    return (f"names undone work (markers: {', '.join(result['matched_markers'])}) and no open goal "
            f"that holds it")


def remedy(result: Dict[str, Any]) -> str:
    """What the closer does about a refusal."""
    if result["parked_holders"]:
        first = result["parked_holders"][0]
        return (f"Raise it to HIGH, which commits it (aspirations-update-goal.sh --source <its queue> "
                f"{first} priority HIGH), and retry. It holds nothing the owner asked for? Name it in "
                f"other words than \"deferred to\" and \"carried by\"." + _OVERRIDE)
    return REMEDY


# Conservative residual markers — Step 8.55 vocabulary, tightened to phrases
# that rarely appear in a fully-executed goal's outcome. Bare "follow-up" /
# "remainder" / "successor" mostly occur while NAMING the filed carrier, in
# which case accept path 1 lifts the block.
#
# THE LOOKBEHINDS BELOW BELONG TO `follow_up` ALONE. This comment used to say
# "the negative lookbehinds strip the common benign negations" without naming a
# marker, which reads as a property of all three — and `remainder`/`successor`
# had NOTHING. That sentence is how the gap survived review ().
# Those two are now guarded differently and for a different reason, by
# `_noun_marker_survives` below: they are bare common NOUNS, not phrases, so
# negation was never their main defect (guard-1923, guard-1024).
RESIDUAL_MARKERS: List[Tuple[str, re.Pattern]] = [
    ("no_code_written",
     re.compile(r"\bno\s+(?:product\s+|new\s+)?code\s+(?:was\s+)?written\b",
                re.IGNORECASE)),
    # Read hit by hit through _spec_only_survives (): "only" can be a restriction.
    ("spec_only",
     re.compile(r"\b(?:spec(?:ification)?|criteria|spec\s*/\s*criteria)\s+only\b",
                re.IGNORECASE)),
    ("drafted_not_sent",
     re.compile(r"\bdrafted,?\s+(?:but\s+)?not\s+sent\b", re.IGNORECASE)),
    ("out_of_scope_this_pass",
     re.compile(r"\bout\s+of\s+scope\s+(?:for\s+)?this\s+pass\b",
                re.IGNORECASE)),
    ("deferred_to",
     # A negated deferral ("Deferred to none.", "deferred to nobody") asserts no
     # work remains (); a deferral to a goal id or a named owner still matches.
     re.compile(r"\bdeferred\s+to\b(?!\s+(?:none|nobody|nothing|no\s+one)\b)",
                re.IGNORECASE)),
    ("follow_up",
     re.compile(r"(?<!\bno\s)(?<!without\s)\bfollow-up\b", re.IGNORECASE)),
    ("remainder",
     re.compile(r"\bremainder\b", re.IGNORECASE)),
    ("successor",
     re.compile(r"\bsuccessor\b", re.IGNORECASE)),
]

# --- Bare-noun marker guard () -----------------------------------
# `remainder` and `successor` are bare common English nouns. Unlike every other
# entry above — all of which are PHRASES that assert incompleteness ("no code
# written", "deferred to") — the noun alone asserts nothing, so it matches
# ordinary prose about an unrelated subject. Measured over the whole override
# ledger (37 rows, 2026-08-30): of the 16 rows these two markers produced, ~7
# were the noun in a non-work sense and ~4 were an author saying they
# DELIBERATELY DID NOT file one. guard-1923 prescribes the remedy for a
# polysemous token: do not drop it, NARROW it to the referent form.
#
# TWO DISTINCT DEFECTS, and conflating them is why one guard cannot fix both:
#
#   class A — the noun with a non-work referent: "its successor
#     LogCustomEvent", "the remainder of that function", "carried into the
#     successor comment". There is NO negation anywhere in these clauses, so a
#     negation guard is structurally incapable of touching them. They need an
#     ANCHOR to work vocabulary (_WORK_CONTEXT_RE).
#
#   class B — a filing DECLINE: "Did not file a successor", "No successor goal
#     filed", "Filing a successor would re-open finished work". These need
#     negation/subjunctive detection (_FILING_DECLINE_RE).
#
# THE NEGATION MUST SCOPE TO THE FILING VERB, NEVER TO THE WORK VERB. This is
# the trap that makes a blanket negation guard wrong: "The remainder was not
# attempted" is a NEGATED clause that asserts residual work EXISTS, and it is a
# standing positive control in the gate's own tests. So _FILING_DECLINE_RE
# matches negation adjacent to file/create/open, and deliberately does not fire
# on "not attempted".
#
# SCOPE HONESTLY STATED: this narrows, it does not eliminate. Two class-A rows
# in the ledger survive by construction because their clauses genuinely contain
# work vocabulary — "were carried into the successor comment" (carrier verb,
# code-comment referent) and prose ABOUT successor goals as a concept. Per
# guard-1892 the residue is a WORDING problem that no match-time parsing
# repairs; the remaining lever is the marker vocabulary, not more machinery.
_NOUN_MARKERS = ("remainder", "successor")

# A DECLINE to file a carrier, in the four shapes the ledger and the carrier store show:
# negation before the noun, negation of the filing verb after it, the subjunctive "filing one
# would ..." form, and a LABEL whose value is none ("SUCCESSOR: none filed.", the whole clause
# the gate filed  from, the day after the same reading was added for `deferred to none`).
# The label form needs the colon or equals sign, so prose that merely holds the word none
# ("none of the remainder was attempted") is not a label and still counts. One note in 1,648 holds the
# label form (one snapshot, 2026-12-02): 's, which quotes the phrase that filed it.
_FILING_DECLINE_RE = re.compile(
    r"\b(?:no|not|never)\b[^.;\n]{0,40}?\b(?:successor|remainder)\b"
    r"|\b(?:successor|remainder)\b[^.;\n]{0,40}?"
    r"\b(?:not|never)\s+(?:been\s+)?(?:filed|created|opened|raised)\b"
    r"|\b(?:filing|file)\b[^.;\n]{0,40}?\bwould\b"
    r"|\b(?:successor|remainder)\b[^.;:=\n]{0,20}?[:=][ \t]*(?:none|nothing|n/a)\b(?!\s+of\b)",
    re.IGNORECASE,
)

# Vocabulary that makes the noun refer to WORK rather than to an API, a code
# comment, a data field, or a lane label. Deliberately narrow: an unanchored
# noun is the defect being fixed, so absence of this vocabulary suppresses.
#
# `\b` IS NOT AN IDENTIFIER BOUNDARY, and that gap cost a spurious HIGH goal
# (). `-`, `.` and `/` are all non-word characters, so `\bgoal\b`
# matches the HEAD of `goal-eligible`, `goal-selector.py`, `world/pending/x`.
# An identifier is machine text, not the author asserting that work remains,
# so anchoring on one lets any clause quoting a command read as work context.
# MEASURED (, 2026-09-05): its note says "`skill` is argparse
# REMAINDER ... `goal-eligible --role reducer`" — a sentence announcing NEW
# TEST COVERAGE. `remainder` fired three times; `_noun_marker_survives`
# correctly suppressed two, and the third survived on `goal` inside
# `goal-eligible`. The gate refused the close and Layer-D auto-filed
#  HIGH, which sat at rank 3 of 1,881 candidates until it was closed
# by hand as moot.
#
# THE TRAILING GUARD EXCLUDES ONLY THE IDENTIFIER **HEAD** — deliberately, and
# the asymmetry is the whole design. A leading guard would also drop `filed` in
# "re-filed", `deferred` in "auto-deferred", `carried` in "hand-carried": those
# are ordinary English work prose, and losing them costs a FALSE NEGATIVE,
# which this module ranks as strictly worse than a false positive (see the
# marker-list note above). guard-1901 governs the direction — this predicate is
# a REQUIREMENT for blocking, so narrowing it weakens the gate — and its
# mandated question ("what NEW input now passes?") has an enumerated answer: a
# clause whose ONLY work word is an identifier head, e.g. "The remainder is in
# the deferred-work lane." Measured over 438 real outcome_notes (guard-2201,
# one snapshot, both patterns): exactly ONE verdict changes,  itself.
# Zero collateral. Controls live in test_residual_work_gate.py.
_WORK_CONTEXT_RE = re.compile(
    r"\b(?:goal|goals|task|tasks|carrier|file|filed|files|filing|carry|"
    r"carried|carries|attempted|unfinished|undone|remains|remaining|"
    r"outstanding|pending|deferred|executed|implemented|addressed|"
    # declin* is work context, not a decline-to-file: "Remainder declined by
    # the owner" asserts a remainder EXISTS and routes it to accept path 3.
    # Safe against class B because _FILING_DECLINE_RE runs FIRST and has
    # already returned on "did not file a successor" and friends.
    r"declined|declines|decline)\b(?!-|[./]\w)",
    re.IGNORECASE,
)

# THE WORK WORD MUST SIT NEAR THE NOUN (). The clause is a SENTENCE in a
# hard-wrapped note but a whole closure-table ROW in an unwrapped one (300 to 500
# characters), so "somewhere in the clause" reached words that have nothing to do
# with the noun. Two finished closes filed a HIGH carrier that way: a `remainder` in
# its arithmetic sense matched `goal` 118 characters later ("in the goal's progress
# note"), and another matched `carry` and `carries` 191 and 277 characters EARLIER
# ("flooring with carry", "a copy that carries the same lines"). Measured over 1,478
# real outcome_notes (772 completed), one snapshot (guard-2201): 50 noun hits pass
# the guard; read by hand, every one that claims undone work has its work word within
# 88 characters (the widest: "its code-side remainder, that no test pins the values,
# is filed as g-N"), and the two false carriers sit at 118 and 191. 100 separates
# them. On the corpus it takes the noun marker off 4 notes: 2 then match nothing
# (, a data-sense "unachievable remainder", and , a merged twin)
# and 2 still block on another marker (, ); 60 would also have
# dropped the 88.
# The gap counts the characters between the noun and the nearest edge of the work word.
# NARROWING weakens a gate that BLOCKS (guard-1901, guard-4315): a clause whose only
# work word lies beyond the window stops blocking on this marker. The six phrase
# markers are untouched by it and so is every carrier citation; the tests in
# test_residual_work_false_carriers.py pin both sides.
_WORK_CONTEXT_WINDOW = 100

# --- Quoted text is MENTIONED, not asserted () -------------------------
# guard-4049: the gate cannot tell a note that DOES a thing from one that QUOTES it.
# A commit subject pasted in as evidence ("... ( follow-up) (#296)", wrapped
# across two lines) is the author naming text, and the marker inside it filed a
# carrier for work that had shipped. The cut is the NON-ASSERTED REGION (guard-5254),
# never a wider suppression vocabulary: before the markers are scanned, a double-quoted
# span of two or more words and a backtick span are blanked to spaces, offsets and
# newlines kept so every later clause lookup lines up.
# WHAT IS NOT CUT, each resolved toward DENY (guard-4315): a lone quoted word (scare
# quotes around an assertion read the same), an opening mark that follows a letter or
# digit or a closing mark that is followed by one (an inch mark: 5" bracket), a double
# quote that pairs across more than 300 characters, an odd number of backticks on a
# line (a fence line or a stray mark), and a code span over 200 characters. A marker
# OUTSIDE the quotes in the same note still fires. Measured over the same 1,478 notes:
# 2,394 double-quoted spans, one marker hit inside any quoted or code span (a data-sense
# "remainder" in a quoted description, on a skipped goal), none genuine.
_DOUBLE_QUOTED_RE = re.compile(r'(?<![\w"])"(?=\S)([^"]{1,300})(?<=\S)"(?!\w)')
_BACKTICK_SPAN_RE = re.compile(r"`[^`\n]{1,200}`")
_NOT_NEWLINE_RE = re.compile(r"[^\n]")


# One id pattern for both gates, so a letter-suffixed sub-goal (-c) is read
# whole and not as its parent  (guard-2414). Seq is open-ended: guard-1161.
GOAL_ID_RE = CARRIER_ID_RE

# Vocabulary that marks a nearby goal id as a CARRIER citation rather than an
# incidental cross-reference. Window below is ±120 chars — wider than the
# dedup proximity (80) because citations often carry a parenthetical between
# the verb and the id.
CARRIER_VOCAB_RE = re.compile(
    r"\b(?:carried|carrier|carries|filed|files|successor|follow-up|"
    r"remainder|deferred|tracked|routed|owns)\b",
    re.IGNORECASE,
)
CARRIER_WINDOW = 120

# The words that say a goal HOLDS what this one leaves: "deferred to g-N", "carried by g-N". Up to
# three plain words may stand before the id ("carried by the live successor g-N"). A list in the same
# sentence is read on, in the forms closers write: "g-N (server half), g-M and the client half by g-K".
# Whatever else follows is a mention ("found by g-M", "with its reads g-M"), and a list in bullets or
# parted by ";" is read to its first goal only. Measured 2026-12-27 over the 984 finished notes of the
# live store: of 122 uses 106 name a goal, 7 of them more than one.
_HELD_ID = r"[`'\"*_(\[]{0,3}(" + GOAL_ID_RE.pattern + r")[`'\"*_)\]]{0,3}"
HOLDER_RE = re.compile(r"(?<![a-z])(?:deferred[\s-]+to|carried[\s-]+by)(?![a-z])[\s:*_]*"
                       r"(?:(?!g-\d)[\w'’-]+,?\s+){0,3}" + _HELD_ID, re.IGNORECASE)
_NEXT_HOLDER_RE = re.compile(
    r"(?:\s*\([^()]*\))?\s*(?:(?:,|\band\b|\bor\b|\bplus\b|[&/+])\s*){1,3}(?:(?:also|then)\s+)?"
    # "goal g-M", "by g-M", or a named part before the "by": not "the one found by g-M", and no
    # clause of its own ("the bug was first seen by g-M")
    r"(?:goals?\s+|(?:(?:the|its|their|outcomes?|rows?|parts?)\s+"
    r"(?:(?!g-\d|(?:is|are|was|were|be|been|being)\s)[\w'’-]+\s+){0,9}"
    r"(?<!ed\s)(?<!found\s))?(?:by|to)\s+)?" + _HELD_ID, re.IGNORECASE)

OWNER_DECLINE_RE = re.compile(
    r"(?:\bowner\b.{0,40}?\bdeclin\w+|\bdeclined\s+by\s+(?:the\s+)?"
    r"(?:owner|user)\b|\buser\s+declined\b)",
    re.IGNORECASE | re.DOTALL,
)

# --- Accept path 4: PROVENANCE () ---------------------------------
# A residual marker and an ATTRIBUTION DISCLAIMER are lexically identical:
# "No code was written" reads the same whether it means "the work is undone"
# or "someone else already did it". The canonical clause () is
# BOTH at once — it trips `no_code_written` and, in the same breath, names
# the artifact that refutes it.
#
# Two conjuncts are required, and each covers the other's failure mode:
#   ATTRIBUTION_RE  — credits the work to somewhere else. Action-shaped
#                     phrases ONLY: guard-1892 forbids matcher text that is
#                     the NAME of a rule/policy, because such a phrase fires
#                     on the rule's READERSHIP rather than on the work.
#   ARTIFACT_REF_RE — a concrete, checkable referent (PR number or commit
#                     sha). Attribution prose alone is unfalsifiable; a
#                     named artifact is something a reader can go check.
#
# PRESENCE IS NOT REACHABILITY (guard-3398, guard-4556). The right proof is
# the remote — `gh pr view <N>` reporting MERGED, or `git merge-base
# --is-ancestor <sha> origin/main`. This gate CANNOT run either: the module
# contract above is "reads no environment variables; no subprocess calls",
# and it executes inside the daemon's write lock. So this path is INFERRED,
# is ranked LAST with the other inferred signal, and is reported separately
# as `provenance_found` so an auditor can tell which path lifted the block.
# Do NOT promote it above the queue-verified carrier or the explicit
# override — an inferred signal must never pre-empt an explicit one, which
# is the precedence bug  already paid for once.
ATTRIBUTION_RE = re.compile(
    r"\b(?:landed\s+in|shipped\s+in|merged\s+(?:in|as|at)|"
    r"was\s+already\s+(?:shipped|done|merged|implemented|fixed|landed)|"
    r"already\s+(?:shipped|done|merged|implemented|fixed|landed)|"
    r"(?:work|fix|change)\s+(?:was\s+)?(?:done|written|implemented)\s+by|"
    r"implemented\s+in)\b",
    re.IGNORECASE,
)

# Hex-sha shape with at least one digit — the digit requirement keeps
# ordinary a-f words ("defaced", "deadbeef") from reading as commits.
ARTIFACT_REF_RE = re.compile(
    r"(?:\bPR\s*#?\d+\b|\bpull/\d+\b|\b(?=[0-9a-f]*\d)[0-9a-f]{7,40}\b)",
    re.IGNORECASE,
)

LEDGER_BASENAME = "residual-work-overrides.jsonl"


def _split_sentences(text: str) -> List[str]:
    """Cheap sentence split — good enough to lift a residual clause for the
    successor title. Newlines and .!? all terminate."""
    parts = re.split(r"(?<=[.!?])\s+|\n+", text)
    return [p.strip() for p in parts if p.strip()]


def _residual_clause_span(text: str, first_match_start: int) -> Tuple[str, int]:
    """(the sentence containing the first matched marker, its offset in text)."""
    pos = 0
    for sent in _split_sentences(text):
        idx = text.find(sent, pos)
        if idx < 0:
            idx = pos
        if idx <= first_match_start < idx + len(sent):
            return sent, idx
        pos = idx + len(sent)
    # Fallback: a window around the match.
    lo = max(0, first_match_start - 60)
    window = text[lo:first_match_start + 90]
    return window.strip(), lo + len(window) - len(window.lstrip())


def _residual_clause(text: str, first_match_start: int) -> str:
    """The sentence containing the first matched marker."""
    return _residual_clause_span(text, first_match_start)[0]


def _mask_quoted_spans(text: str) -> str:
    """text with each quoted region blanked to spaces: same length, same newlines.

    What counts as quoted, and what deliberately does not, is the comment above
    _DOUBLE_QUOTED_RE.
    """
    def blank(m: "re.Match[str]") -> str:
        return _NOT_NEWLINE_RE.sub(" ", m.group(0))

    def blank_phrase(m: "re.Match[str]") -> str:
        return blank(m) if re.search(r"\s", m.group(1)) else m.group(0)

    masked = _DOUBLE_QUOTED_RE.sub(blank_phrase, text)
    lines = []
    for line in masked.split("\n"):
        if line.count("`") % 2 == 0:
            line = _BACKTICK_SPAN_RE.sub(blank, line)
        lines.append(line)
    return "\n".join(lines)


def _noun_marker_survives(text: str, start: int, end: int) -> bool:
    """True when a bare-noun marker hit [start, end) is a REAL claim that work remains.

    Scoped to the SENTENCE containing the hit, not the whole note: a long
    outcome_note routinely discusses successors and remainders in several
    unrelated senses, and widening the window would let any one work-shaped
    sentence license every other match in the note. Inside that sentence the
    work word must also lie within _WORK_CONTEXT_WINDOW characters of the noun
    (g-115-16777): an unwrapped note's sentence is a whole table row.
    """
    clause, offset = _residual_clause_span(text, start)
    if _FILING_DECLINE_RE.search(clause):
        return False
    noun_start, noun_end = start - offset, end - offset
    for word in _WORK_CONTEXT_RE.finditer(clause):
        gap = (word.start() - noun_end if word.start() >= noun_end
               else noun_start - word.end())
        if gap <= _WORK_CONTEXT_WINDOW:
            return True
    return False


# --- spec_only guard () --------------------------------------------------------------
# "<spec or criteria> only" has two readings. (1) The deliverable is only the spec or the criteria
# and the build remains: the claim this marker exists for. (2) "only" is an adverb on the words
# around it: "bid by default with named hard criteria only", "criteria only when the list is long",
# "the spec only needs the one literal". The regex matches the words and cannot tell them apart, so a
# completed decision that RESTRICTED by criteria was refused as unfinished work and a carrier nobody
# needed was filed. A hit is dropped only on a clear reading-(2) cue, and every ambiguity resolves
# toward DENY (guard-4315, guard-1901): the narrowing must never add a false negative to be rid of a
# false positive. Two cues, each void when the sentence names a work state (_SPEC_ONLY_WORK_STATE_RE):
#   after "only":  a condition word on the same line ("criteria only when ...", "spec only if ...").
#   before "criteria only" (the plain criteria arm: not "spec only", not "spec / criteria only"):  the
#     nearest of with, by, on, using, against or per (the one that governs the criteria), then up to six
#     plain words, at least one of them not a determiner, and no punctuation before the hit ("with named
#     hard criteria only"). "with the criteria only", "Per the owner, criteria only" and "went with
#     criteria only" stand, and so does a preposition that follows a completion verb ("Closed with draft
#     criteria only").
# The hit is found on the copy with quoted text blanked; everything else is read from the note as written,
# which can only keep a hit (a quote mark between a cue and the hit breaks the cue).
# NOT cues, because each can follow a work-state claim: "for" ("spec only for now"), "to" ("limited to
# spec only"), "in", "with" after "only", and any verb after "only" ("criteria only drafted"). A
# reading-(2) sentence of those shapes still blocks; its refusal (aspirations.py, "BLOCKED: closing
# ... names undone work") tells the closer to revise the note and retry, or to cite a live carrier,
# record an owner decline, or pass an audited --override-residual. Measured on 70 hand-labelled
# sentences, each labelled by reading it before any predicate ran (guard-3845): 43 state the work, 27
# do not. This guard keeps 43 of 43 and drops 16 of 27; the goal's candidate (a) as worded keeps 28 of
# 43, and its (b) keeps 11 of 43 and breaks two pinned tests. On 2026-12-04 this world held no stored
# hit to drop: 0 in 2,425 outcome_notes, 0 in 104 override rows, 0 in 86 auto-filed carriers.
_SPEC_ONLY_WORK_STATE_RE = re.compile(
    r"\b(?:wrote|written|drafted|delivered|defined|produced|implemented|implementation|built|code"
    r"|started|remains?|remaining|pending|acceptance|verification)\b", re.IGNORECASE)
_SPEC_ONLY_CONDITION_RE = re.compile(
    r"[ \t]+(?:when|whenever|if|unless|where|after|under)\b", re.IGNORECASE)
_SPEC_ONLY_RESTRICTION_RE = re.compile(
    r"\b(?:with|by|on|using|against|per)\s+"
    r"((?:(?!(?:with|by|on|using|against|per)\b)[\w'’/-]+\s+){0,6})\Z", re.IGNORECASE)
_SPEC_ONLY_DETERMINERS = frozenset((
    "the", "a", "an", "these", "those", "this", "that", "its", "their", "our", "all", "each", "any"))
_SPEC_ONLY_COMPLETION_WORDS = frozenset((
    "closed", "completed", "done", "finished", "shipped", "landed", "went", "ended", "stopped",
    "stayed", "settled", "left"))


def _spec_only_survives(text: str, start: int, end: int) -> bool:
    """False when the spec_only hit [start, end) carries a clear reading-(2) cue and its sentence
    names no work state; True when the hit stands."""
    clause, offset = _residual_clause_span(text, start)
    if _SPEC_ONLY_WORK_STATE_RE.search(clause):
        return True
    if _SPEC_ONLY_CONDITION_RE.match(text, end):
        return False
    if not re.fullmatch(r"criteria\s+only", text[start:end], re.IGNORECASE):
        return True
    before = text[offset:start]
    m = _SPEC_ONLY_RESTRICTION_RE.search(before)
    if not m or all(w.lower() in _SPEC_ONLY_DETERMINERS for w in m.group(1).split()):
        return True
    verb = re.findall(r"[A-Za-z]+", before[:m.start()])[-1:]
    return bool(verb) and verb[0].lower() in _SPEC_ONLY_COMPLETION_WORDS


def _without_superseded_rows(text: str) -> str:
    """The note minus every OUTCOME row that a later "(corrected)" row for the same
    outcome replaces; closure_evidence.parse_rows owns that grammar. Left in, a
    replaced NOT MET row still trips the deferral markers, so the in-place repair
    goal-schemas.md prescribes ended in a refusal and an --override-residual."""
    parsed = parse_rows(text)
    # A header a standing row also carries stays: dropping by text would drop that row too.
    replaced = ({e["header"] for e in parsed["superseded"]}
                - {e["header"] for e in parsed["rows"] + parsed["malformed"]})
    if not replaced:
        return text
    kept: List[str] = []
    dropping = False
    for line in text.splitlines():
        head = line.strip()
        if head in replaced or head[:160] in replaced:
            dropping = True
            continue
        if dropping and not (ROW_RE.match(line) or _ends_row(line)):
            continue
        dropping = False
        kept.append(line)
    return "\n".join(kept).strip()


def _judged_text(note: str) -> str:
    """The note as the readers here take it: a row that stands in the middle of a line is a
    row too (g-386-07) and starts one, and a row a corrected one replaced is gone."""
    return _without_superseded_rows("\n".join(_row_lines(note.strip())))


def _in_outcome_row(text: str, pos: int) -> bool:
    """True when offset `pos` of `text` lies inside an OUTCOME row: from a header
    line (closure_evidence.ROW_RE) to the next header or the first line that
    _ends_row(). A marker there is a row's own claim (a NOT MET row, or a MET row
    that defers part of its work)."""
    in_row = False
    offset = 0
    for line in text.splitlines(keepends=True):
        bare = line.rstrip("\r\n")
        if ROW_RE.match(bare):
            in_row = True
        elif in_row and _ends_row(bare):
            in_row = False
        if offset <= pos < offset + len(line):
            return in_row
        offset += len(line)
    return False


# --- `no code written` is a fact about the UNIT, not a claim about an outcome () ---
# Every other phrase marker says a DELIVERABLE is incomplete ("spec only", "drafted, not sent",
# "deferred to"). "No code written" says only what a unit DID, and a measurement, a decision or an
# audit unit is meant to write none: a pass-log label ("Unit: observation, no code written."), a
# decision ("No code was written ... a new test would duplicate guards that are live") and a
# "none was needed" all trip it. The undone-outcome claim lives in the evidence table: a close that
# carries one states each outcome's status in its rows, and gates/closure_evidence.py already
# refuses a NOT MET row that names no live carrier. So in a note WITH a table, an unscoped hit
# OUTSIDE the rows describes the unit and does not count.
# WHAT STILL COUNTS, each resolved toward DENY (guard-4315): a note with no table (the prose is the
# only claim it makes), a hit inside a row (a row's own claim), and an absence scoped to a named
# part of the deliverable ("no code was written for the retry path"; only "for this unit" and its
# kin read as the unit). The other five phrase markers are untouched.
# MEASURED on one snapshot (guard-2201, 2026-12-02, 1,648 outcome_notes): 7 notes hold the phrase. In 5 it
# sits only outside the rows of a table, and they stop matching it (2 of them still block on `deferred to`);
# the other 2 have no table and still match. The override ledger holds 14 rows for it, and no justification
# in them says work was left undone. Over the whole corpus 6 notes change and none gains a marker.
_NO_CODE_PART_SCOPE_RE = re.compile(
    r"\s+for\s+(?!(?:this|the\s+current)\s+(?:unit|pass|goal|iteration|cycle|session|turn|run)\b)",
    re.IGNORECASE,
)


def _no_code_written_survives(text: str, start: int, end: int, has_table: bool) -> bool:
    """True when a `no_code_written` hit [start, end) of `text` is a claim that work remains."""
    if not has_table or _in_outcome_row(text, start):
        return True
    return bool(_NO_CODE_PART_SCOPE_RE.match(text, end))


def _extract_carrier_candidates(text: str) -> List[str]:
    """Goal ids within CARRIER_WINDOW chars of carrier vocabulary."""
    vocab_spans = [m.start() for m in CARRIER_VOCAB_RE.finditer(text)]
    out: List[str] = []
    for m in GOAL_ID_RE.finditer(text):
        if any(abs(m.start() - v) <= CARRIER_WINDOW for v in vocab_spans):
            if m.group(0) not in out:
                out.append(m.group(0))
    return out


def _named_holders(goal: Dict[str, Any], text: str) -> List[str]:
    """The goals `goal` says hold its rest, itself left out: each one HOLDER_RE finds in `text` with
    the list it opens, where a quoted phrase is mentioned and not claimed, and each it re-deferred an
    outcome to."""
    scan = _mask_quoted_spans(text)
    named = []
    for said in HOLDER_RE.finditer(text):
        held = said if scan[said.start()] != " " else None
        while held:
            named.append(held.group(1).lower())
            held = _NEXT_HOLDER_RE.match(text, held.end())
    named += [str(e.get("re_deferred_to") or "").lower() for e in goal.get(OWED) or []
              if isinstance(e, dict) and e.get("disposition") == "re-deferred"]
    own = str(goal.get("id") or "").lower()
    return [gid for gid in dict.fromkeys(named) if gid and gid != own]


def holding_statuses(goal: Dict[str, Any]) -> Tuple[str, ...]:
    """The statuses in which a goal holds what `goal` leaves: any open one, and for what the owner
    asked for a committed one."""
    return COMMITTED_STATUSES if owner_asked(goal) else CARRIER_STATUSES


def _parked_holders(goal: Dict[str, Any], text: str,
                    items: Optional[List[Dict[str, Any]]],
                    other_items: Optional[List[Dict[str, Any]]]) -> List[str]:
    """The parked goals the note of `goal` leaves what the owner asked for with. Each named holder
    answers for its own part, in a NOT MET row too, so none of them may be parked. The other goals such
    a row names answer it together (gates.closure_evidence): one committed goal is enough."""
    if not owner_asked(goal):
        return []
    parked: List[str] = []
    for claim in ([[gid] for gid in _named_holders(goal, text)]
                  + [named for named, _entry in owed_deferral_pairs(goal, text)]):
        status = {gid: _lookup_goal_status(gid, items, other_items) for gid in claim}
        if not any(s in COMMITTED_STATUSES for s in status.values()):
            parked += [gid for gid, s in status.items() if s == PARKED]
    return list(dict.fromkeys(parked))


def _lookup_goal_record(gid: str,
                        items: Optional[List[Dict[str, Any]]],
                        other_items: Optional[List[Dict[str, Any]]]
                        ) -> Optional[Dict[str, Any]]:
    """The goal record for `gid` across the target queue and THE OTHER queue,
    or None when not found. The first queue that holds it answers (ids are
    globally unique by convention), and in that queue the copy that is not
    superseded, as in aspirations.find_goal_in_aspirations: a re-homed goal
    leaves a `superseded` pointer behind, which came first in all 58 pairs of
    2026-12-27. Read by position it made a live carrier look closed
    (g-115-14094 was refused on it, and the gate filed a goal for work another
    goal held). Both arguments must be genuinely different queues — see the
    module docstring; passing the same queue twice silently halves the search
    space and reports live carriers as dead."""
    for source in (items, other_items):
        pointer = None
        for asp in source or []:
            for g in asp.get("goals", []) or []:
                if g.get("id") == gid:
                    if g.get("status") != "superseded":
                        return g
                    pointer = pointer or g
        if pointer is not None:
            return pointer
    return None


def _lookup_goal_status(gid: str,
                        items: Optional[List[Dict[str, Any]]],
                        other_items: Optional[List[Dict[str, Any]]]
                        ) -> Optional[str]:
    """Status of goal `gid`, or None when not found. Thin wrapper over
    `_lookup_goal_record` so the two-queue scan has ONE implementation."""
    rec = _lookup_goal_record(gid, items, other_items)
    return rec.get("status") if rec else None


def _append_override_ledger(world_dir: Optional[Path], record: Dict[str, Any]
                            ) -> None:
    """Fail-open audit append — same contract as the sibling gates."""
    if world_dir is None:
        return
    try:
        locked_append_jsonl(str(Path(world_dir) / LEDGER_BASENAME), record)
    except Exception as exc:  # noqa: BLE001 — audit must never block the gate
        print(f"[residual-work-gate] override ledger append failed: {exc}",
              file=sys.stderr)


def evaluate(goal_id: str,
             outcome_note: str,
             override: Optional[str],
             items: Optional[List[Dict[str, Any]]],
             other_items: Optional[List[Dict[str, Any]]],
             world_dir: Optional[Path],
             agent_name: str = "") -> Dict[str, Any]:
    result: Dict[str, Any] = {
        "would_block": False,
        "matched_markers": [],
        "parked_holders": [],
        "residual_clause": None,
        "carrier_refs_found": [],
        "own_provenance_found": False,
        "owner_decline_found": False,
        "provenance_found": False,
        "goal_id": goal_id,
        "override_applied": None,
        "skipped_reason": None,
    }

    text = (outcome_note or "").strip()
    if not text:
        # Layer A owns narrative discipline; an empty note has nothing to
        # scan and blocking on absence would refuse every legacy close.
        result["skipped_reason"] = "empty_outcome_note"
        return result
    text = _judged_text(text)
    has_table = bool(parse_rows(text)["rows"])
    # The markers are LOCATED on a copy whose quoted regions are blanked ().
    # Offsets are identical, and every other read of the note, the work-word check around
    # a located noun included, uses the note as written: a quoted work word still counts
    # as evidence of work, which is the DENY side (guard-4315).
    scan_text = _mask_quoted_spans(text)

    first_start: Optional[int] = None
    for name, rx in RESIDUAL_MARKERS:
        # Bare-noun markers scan EVERY occurrence and keep the first one that
        # survives the guard. `search` would stop at the first hit, so a note
        # whose opening prose mentions "its successor" in an API sense would
        # mask a genuine residual later in the same note.
        if name in _NOUN_MARKERS:
            m = next((h for h in rx.finditer(scan_text)
                      if _noun_marker_survives(text, h.start(), h.end())), None)
        elif name == "spec_only":
            # Likewise: a restriction hit must not mask a work-state hit later in the note.
            m = next((h for h in rx.finditer(scan_text)
                      if _spec_only_survives(text, h.start(), h.end())), None)
        elif name == "no_code_written":
            m = next((h for h in rx.finditer(scan_text)
                      if _no_code_written_survives(text, h.start(), h.end(), has_table)), None)
        else:
            m = rx.search(scan_text)
        if m:
            result["matched_markers"].append(name)
            if first_start is None or m.start() < first_start:
                first_start = m.start()
    own_record = _lookup_goal_record(goal_id, items, other_items) or {}
    # What the owner asked for, left with a parked goal (module docstring). It needs no marker: "Done
    # A. The rest is carried by g-N." holds none.
    result["parked_holders"] = _parked_holders(own_record, text, items, other_items)
    if not result["matched_markers"] and not result["parked_holders"]:
        return result

    # Accept signals are computed WITHOUT early return (), then
    # ranked by how much we trust them. Early-returning is what let a signal
    # INFERRED from prose pre-empt one the caller stated EXPLICITLY — see the
    # PRECEDENCE note in the module docstring for the measured incident.
    live_found = False
    for gid in _extract_carrier_candidates(text):
        if gid == goal_id:
            continue  # self-citation is not a carrier
        status = _lookup_goal_status(gid, items, other_items)
        live = status in holding_statuses(own_record)
        result["carrier_refs_found"].append(
            {"goal_id": gid, "live": live, "status": status})
        if live:
            live_found = True
    result["owner_decline_found"] = bool(OWNER_DECLINE_RE.search(text))

    # The clause behind the first marker — computed ONCE here because three
    # separate consumers need it below (the override audit row, the
    # provenance scan, and the refusal).
    clause = _residual_clause(text, first_start or 0)
    if result["parked_holders"]:
        named = re.search(rf"\b{re.escape(result['parked_holders'][0])}(?![\w-])", text, re.IGNORECASE)
        clause = (_residual_clause(text, named.start()) if named else
                  "(none: an outcome this goal took over is re-deferred to it)")

    # Provenance is scanned against the CLAUSE, never the whole note. A long
    # outcome_note routinely cites some PR and says "already done" about a
    # DIFFERENT matter than the one that tripped the marker; scanning the
    # whole text would let any unrelated citation suppress a real residual.
    # Requiring both conjuncts inside the one sentence that tripped the
    # marker is what keeps this from becoming a blanket bypass.
    result["provenance_found"] = bool(
        ATTRIBUTION_RE.search(clause) and ARTIFACT_REF_RE.search(clause))

    # --- Accept path 1b: OWN-PROVENANCE citation () ---------------
    # A goal that holds what another left open carries `origin_signal`
    # "residual:<parent>". When such a carrier is executed, the honest
    # outcome_note explains where it came from — and that explanation must
    # quote the parent's residual language to be intelligible. The marker then
    # fires on the QUOTATION, over work the note is reporting as DONE.
    #
    # MEASURED (, 2026-09-03): the close of the carrier for 
    # was refused off the sentence "the previous unit ( ...) closed
    # while its outcome_note named the merge as follow-up work with no live
    # carrier". This is guard-2096's shape exactly — a text detector run over a
    # corpus that DOCUMENTS ITS OWN FINDINGS re-flags every correction it causes.
    #
    # WHY THIS SIGNAL AND NOT "the cited carrier is completed": that broader
    # rule was tried first and is WRONG. It breaks
    # test_completed_carrier_does_not_lift, which pins a genuinely different
    # shape — a FORWARD claim ("residual carried by g-X") whose carrier has
    # completed is ambiguous about ORDERING, because g-X may have completed
    # before this residual ever arose. The shape fixed here is a BACKWARD
    # provenance reference, and `origin_signal` states the parent relationship
    # as stored queue fact rather than inferring it from prose.
    #
    # SCOPED TO A CHARACTER WINDOW AROUND THE MARKER — deliberately NOT to
    # `clause`, and this is the half that was measured wrong first.
    # `_split_sentences` terminates on `\n+` as well as on `.!?`, so in this
    # corpus — where every outcome_note is hard-wrapped at ~78 columns — a
    # "clause" is a LINE, not a sentence. Replaying the real 3,671-char
    #  note proved it: the parent id sits on the physical line
    # BEFORE the marker, so the clause was the bare fragment "outcome_note
    # named the merge as follow-up work with no live carrier." and the id fell
    # outside it. The first cut of this path scoped to `clause`, passed its own
    # tests, and did nothing at all to the input it was written for — guard-920
    # exactly (a fixture that reproduced the prose but not the line breaks).
    #
    # CARRIER_WINDOW is REUSED rather than duplicated under a new name: it
    # already means "a goal id this far from the anchor is still plausibly
    # about it", which is the identical question here, and there is no measured
    # reason for the two to differ. Measured distance in the real note: -103.
    #
    # The carrier-VOCABULARY conjunct that _extract_carrier_candidates applies
    # is deliberately NOT reused here, because it tests the wrong relationship.
    # That helper asks "is this id named as the thing CARRYING the residual";
    # path 1b asks "is this id my own recorded PARENT". A provenance sentence
    # need carry no carrier vocabulary at all ("filed by the residual gate off
    # g-X's outcome_note"); in the  note the word "carrier" happens to
    # be nearby only because that sentence is about carriers. Keeping the
    # conjunct would make the path fire on an accident of wording.
    #
    # LIMIT, STATED RATHER THAN PAPERED OVER: a note that BOTH explains
    # provenance AND asserts genuinely new undone work within the same ~240
    # characters will be suppressed. That is guard-1892's residue — a WORDING
    # problem no match-time parsing repairs — and narrowing further would mean
    # parsing unbounded prose, which is the machinery this module already
    # refuses to add. The exposure is bounded by the window and, far more
    # tightly, by the requirement that the cited id be THIS goal's own recorded
    # parent — stored queue state, not an inference from prose.
    own_parent = ""
    signal = str(own_record.get("origin_signal") or "")
    if signal.startswith("residual:"):
        own_parent = signal.split(":", 1)[1].strip()
    if own_parent:
        anchor = first_start or 0
        window = text[max(0, anchor - CARRIER_WINDOW):anchor + CARRIER_WINDOW]
        result["own_provenance_found"] = bool(
            re.search(r"\b" + re.escape(own_parent) + r"\b", window))

    # Accept path 2 — the audited override. Ranked ABOVE the owner-decline
    # inference and evaluated even when a live carrier was found, because an
    # override that was PASSED must always be recorded and always audited:
    # the silent-bypass failure was `override_applied` reading None with an
    # empty ledger while the caller reported success.
    if override:
        result["residual_clause"] = clause
        result["override_applied"] = override
        _append_override_ledger(world_dir, {
            "timestamp": dt.datetime.now().isoformat(timespec="seconds"),
            "goal_id": goal_id,
            "agent": agent_name or None,
            "matched_markers": result["matched_markers"],
            "parked_holders": result["parked_holders"],
            "residual_clause": clause[:300],
            "justification": override,
        })
        return result

    # The owner's ask left with a parked goal: no path below lifts it. Another goal the
    # note cites does not hold that part, and a reading of the prose does not commit it.
    if result["parked_holders"]:
        result["residual_clause"] = clause
        result["would_block"] = True
        return result

    # Accept path 1: live carrier citation (factual, verified against queue
    # state — needs no audit row because nothing was bypassed). Which goal may
    # answer an OUTCOME row is gates/closure_evidence.py's to decide.
    if live_found:
        return result

    # Accept path 1b: own-provenance citation — VERIFIED (origin_signal is
    # stored queue state), so it is ranked here with its live sibling rather
    # than below with the two prose inferences. Reported as its own field so
    # an auditor can tell which path lifted the block (`provenance_found`
    # precedent).
    if result["own_provenance_found"]:
        return result

    # Accept path 3: owner decline, INFERRED from prose. Ranked below the
    # verifiable paths because it cannot be checked against anything.
    if result["owner_decline_found"]:
        return result

    # Accept path 4: PROVENANCE, INFERRED from prose (). The clause
    # credits the work to a named artifact instead of naming work still to do.
    #
    # Without this path the gate selects against the population the framework is
    # actively draining: completed-not-closed goals can ONLY be closed honestly by
    # saying the work was already done by someone else, so the drain lanes
    # (precheck 0.5g.6/0.5g.7) manufacture exactly the sentence this marker
    # punishes. The cheapest way past the gate would be to DELETE the
    # attribution — evidence-laundering that trains false credit.
    if result["provenance_found"]:
        return result

    result["residual_clause"] = clause
    result["would_block"] = True
    return result


def hand_over(goal: Dict[str, Any], items: List[Dict[str, Any]]) -> List[str]:
    """What an accepted close leaves with the goals that hold its rest. Both close paths call it in
    the write itself, under the lock on `items`, for a real move to completed; it changes records in
    `items` and returns the lines to print. It never refuses: what is wrong on a carrier's side is the
    carrier's to answer at ITS close.

    THE ENTRY (g-378-18070). Each NOT MET row that defers owes one deferred_outcomes entry
    (closure_evidence.owed_deferral_pairs), and gates.deferred_outcomes refuses the carrier's own
    close until it is answered. The table passes a row when ANY goal it names can hold the gap, so the
    entry goes to the first that can (for the owner's ask: the first committed one), else to the first
    this queue does not know (it answered from the other one), else to the first named.

    THE OWNER'S MARK, when the owner asked for `goal`, goes on each committed goal that takes an entry
    or that the note names as a holder (_named_holders). Without it that goal could leave the rest of
    the ask with a parked one at its own close.

    THIS QUEUE ONLY. A carrier in the other one (world <-> this agent's) is not under the held lock:
    writing it would lose a peer's update, and a second lock inside this one can deadlock. It gets a line,
    and goal-deferred-outcome-append.sh adds its entry under its own lock."""
    lines: List[str] = []
    text = _judged_text(str(goal.get("outcome_note") or ""))
    holders = _named_holders(goal, text)

    def rank(gid: str) -> int:
        status = _lookup_goal_status(gid, items, None)
        return 0 if status in holding_statuses(goal) else 1 if status is None else 2

    for named, entry in owed_deferral_pairs(goal, text):
        gid = min(named, key=rank)
        carrier = _lookup_goal_record(gid, items, None)
        if carrier is None:
            lines.append(f"carrier {gid} not in this queue: left to goal-deferred-outcome-append.sh")
            continue
        holders.append(gid)
        held, problems = resolve_append(entry, carrier.get(OWED))
        if problems:
            lines.append(f"carrier {gid} entry not appended ({'; '.join(problems)}): it answers at its own close")
            continue
        carrier[OWED] = held
    for gid in holders:
        holder = _lookup_goal_record(gid, items, None)
        if holder is not None and holder.get("status") in COMMITTED_STATUSES:
            inherit_owner_ask(holder, goal, "holds what is left of")
    return lines
