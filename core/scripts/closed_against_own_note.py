#!/usr/bin/env python3
"""closed_against_own_note.py — pure classifier for the closed-but-note-says-otherwise
detector (g-115-8309). Kept separate from the CLI so it is unit-testable with no store.

THE DEFECT IT COVERS. A goal can sit at a TERMINAL status while its own
outcome_note/progress_note argues it is NOT done. Status is the field that governs
selection, dedup suppression and every downstream sweep, so the note loses silently.
Measured 2026-08-29 (bravo): g-326-736 read `completed` while its note opened
"REOPENED BY ITS OWN CRITERIA - do not re-close on a diagnosis"; it is the sole owner
of a product world-start smoke test, which went dark 2026-08-26..29.

WHY NEITHER NEIGHBOUR COVERS IT: `unblock-parent-status-sweep` fires when a parent goes
terminal (wrong direction); `completed-not-closed-slate` scans OPEN goals carrying a
note (the exact inverse). This is note-vs-STATUS, not note-vs-note.

REPORT-ONLY BY CONSTRUCTION. There is no apply path here and none should be added
without measuring the population first: a wrong reopen is cheap, a wrong auto-close is
not. Reopening also pushes the goal straight into the completed-not-closed population,
where it presents as "open but already has closure evidence" and invites a re-close.

THE FALSE POSITIVE THAT MATTERS, and why `in_quotes` is not decoration. A note
routinely QUOTES a not-done phrase while asserting the opposite -- measured the same
day on g-250-345: "SUPERSEDES the prior note, which ended 'NOT YET APPLIED'. That is no
longer true." A bare substring match calls that closed-against-its-own-note; it is the
opposite. So every hit carries `in_quotes` and `position`, and confidence is computed
from them rather than from the marker alone.
"""
from __future__ import annotations
import re
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Set, Tuple

TERMINAL_STATUSES = ("completed", "skipped", "expired", "superseded")

# FIELD PRECEDENCE (). The two note fields disagree often, and each reader used to
# say something different about which one governs (this classifier unioned them; the
# completed-not-closed slate told its reader the progress_note is "often NEWER"). The rule is
# ONE sentence, imported by every reader that must choose between the fields rather than
# restated, so the readers cannot drift apart again. Mechanism: progress_note_precedence().
FIELD_PRECEDENCE_RULE = ("progress_note and outcome_note are different fields and neither "
                         "wins by name: when the two disagree, the newer one governs.")

# (compiled pattern, strength, label). STRONG = the phrase is an act of reopening or a
# direct instruction about this record. MEDIUM = a not-done assertion that is common in
# ordinary progress prose, so it needs position/quote context to mean anything.
_MARKERS = [
    (re.compile(r"\bREOPEN(?:ED|ING)?\b", re.I), "strong", "reopened"),
    (re.compile(r"\bdo\s+not\s+(?:re-?)?close\b", re.I), "strong", "do-not-close"),
    (re.compile(r"\bcriteri(?:a|on)[^.\n]{0,40}?\b(?:un-?met|not\s+met)\b", re.I), "strong", "criteria-unmet"),
    (re.compile(r"\b(?:un-?met|not\s+met)\b[^.\n]{0,30}?\bcriteri(?:a|on)\b", re.I), "strong", "criteria-unmet"),
    (re.compile(r"\bNOT\s+YET\s+APPLIED\b", re.I), "medium", "not-yet-applied"),
    (re.compile(r"\bSTILL\s+OPEN\b", re.I), "medium", "still-open"),
    # Negative lookbehind measured 2026-08-29, not anticipated: on a `skipped` goal the
    # note routinely reads "closing as skipped, not completed" / "STATUS: skipped, not
    # completed" — that explains the STATUS CHOICE and is the opposite of a not-done
    # claim. Both flagged rows on the first live `skipped` run were this exact shape.
    (re.compile(r"\bnot\s+(?:yet\s+)?(?:done|complete|completed|finished)\b", re.I),
     "medium", "not-done"),
    (re.compile(r"\bremains?\s+(?:open|unmet|incomplete|outstanding)\b", re.I), "medium", "remains-open"),
]

# A quote span is anything between matched ' " ` or a markdown blockquote line.
# A single quote is only a DELIMITER when it is not inside a word. Ordinary
# apostrophes ("the goal's criteria", "didn't finish") otherwise pair up and mark
# the prose between them as quoted — which DOWNGRADES a real finding to `low` and
# drops it from the default report. Measured 2026-08-29 in fresh-eyes review of
# this file: "This goal's three completion criteria are unmet; the executor didn't
# finish" scored `low`, i.e. the incident's own language was invisible. False
# NEGATIVES are the dangerous direction for a detector, so the boundary guards are
# load-bearing, not tidiness. Double quotes and backticks need no guard (they do
# not occur word-internally in English prose).
_QUOTE_SPAN = re.compile(
    r"""(?:(?<![A-Za-z0-9])'[^'\n]{0,400}'(?![A-Za-z0-9])|"[^"\n]{0,400}"|`[^`\n]{0,400}`)""")
_HEAD_CHARS = 300


def _quote_spans(text: str) -> List[tuple]:
    spans = [(m.start(), m.end()) for m in _QUOTE_SPAN.finditer(text)]
    for line_match in re.finditer(r"^[ \t]*>.*$", text, re.M):
        spans.append((line_match.start(), line_match.end()))
    return spans


# "closing as skipped, not completed" / "STATUS: superseded, not completed" explains the
# STATUS CHOICE and is the opposite of a not-done claim. A fixed-width lookbehind cannot
# express this (Python requires one) and the first attempt covered only the literal
# "skipped, " — a second space or any other terminal status slipped straight through
# (measured in fresh-eyes review). Checking the preceding text handles every status and
# any whitespace, in one place.
_STATUS_EXPLANATION = re.compile(
    r"\b(?:skipped|superseded|expired|blocked|cancelled|canceled|decomposed)\s*,\s*$", re.I)


def _explains_status(text: str, pos: int) -> bool:
    return bool(_STATUS_EXPLANATION.search(text[max(0, pos - 40): pos]))


def _in_quotes(pos: int, spans: List[tuple]) -> bool:
    return any(a <= pos < b for a, b in spans)


def _as_text(note: Any) -> str:
    """A note field is text by contract, but `aspirations-update-goal.sh` JSON-decodes its
    value, so a note written as a JSON object is STORED as a dict (g-115-1377/-1379,
    2026-10-27). `.finditer` then raised TypeError: the precheck lane went BLIND and
    close-review-gate's note check failed open on that goal. Flatten rather than skip --
    the dict's values ARE the note, and a skipped note is a silent false negative."""
    if isinstance(note, str):
        return note
    if isinstance(note, dict):
        return "\n".join(f"{k}: {_as_text(v)}" for k, v in note.items())
    if isinstance(note, (list, tuple)):
        return "\n".join(_as_text(v) for v in note)
    return str(note)


def scan_note(note: Any) -> List[Dict[str, Any]]:
    """Every not-done marker in `note`, with the context needed to judge it."""
    if not note:
        return []
    note = _as_text(note)
    spans = _quote_spans(note)
    hits: List[Dict[str, Any]] = []
    for pat, strength, label in _MARKERS:
        for m in pat.finditer(note):
            pos = m.start()
            if label == "not-done" and _explains_status(note, pos):
                continue
            hits.append({
                "label": label,
                "strength": strength,
                "match": m.group(0),
                "pos": pos,
                "position": "head" if pos < _HEAD_CHARS else "body",
                "in_quotes": _in_quotes(pos, spans),
                "context": " ".join(note[max(0, pos - 90): pos + 110].split()),
            })
    return hits


def confidence(hits: List[Dict[str, Any]], *, precedence: bool = True,
               discriminators: bool = True) -> str:
    """high / medium / low / none — from position and quoting, never the marker alone.

    An UNQUOTED strong marker in the note's head is the incident's own shape and the
    only thing that earns `high`. A quoted marker never rises above `low`, because
    quoting is how a note reports someone else's not-done claim -- often to REFUTE it.
    A hit flagged `superseded` scores `low` the same way (see progress_note_precedence), and
    so does a hit flagged `demoted` (see the DISCRIMINATORS block below); `precedence=False`
    and `discriminators=False` score it as if that flag were absent, which is how
    classify_goal reports what each rule changed. scan_note never sets either flag, so the
    close-time gate, which scores scan_note's own output, is unaffected.
    """
    best = "none"
    for h in hits:
        if h["in_quotes"] or (precedence and h.get("superseded")) \
                or (discriminators and h.get("demoted")):
            cand = "low"
        elif h["strength"] == "strong":
            cand = "high" if h["position"] == "head" else "medium"
        else:
            cand = "medium" if h["position"] == "head" else "low"
        if ["none", "low", "medium", "high"].index(cand) > ["none", "low", "medium", "high"].index(best):
            best = cand
    return best


# WHEN IS A PROGRESS_NOTE OLDER THAN THE CLOSE ()? The notes carry no per-block
# timestamps, but the record dates the close (`completed_at`) and every later write
# (`last_modified`, stamped on every successful write). When nothing was written after the
# close, every progress_note block is older than the outcome_note, and the outcome_note is
# the field that governs: a hold the author wrote to their future self ("do not close until
# the check concludes") was in front of the closer, and the closure speaks last. When
# something WAS written after the close, the progress_note may hold the newer word -- that
# is the incident this detector exists for (a retraction appended to a closed goal) -- so the
# flag keeps its tier and the row says why it could not be placed.
#
# WHY NOT MATCH THE HOLD'S IDENTIFIERS AGAINST THE OUTCOME_NOTE. It would need the hold to
# name a guard or a PR and the closure to repeat it, which a stale "partially verified, do
# not close as verified" never does; it would also discharge a genuine reopen that cites the
# same ids the closure claimed. The timestamps decide order without reading prose.
#
# WHY THE REPORT LAYER ONLY. A close that ignores a hold in front of it is the close-time
# gate's job (close-review-gate.py check B, live since 2026-10-06, refuses a HIGH marker
# unless the closer overrides with a logged reason). The gate imports scan_note and
# confidence and never classify_goal, and scan_note never sets `superseded`, so the gate
# scores exactly what it scored before. This lane keeps what the gate cannot see.
#
# THE WINDOW. A close writes more than the status (who closed it, the outcome class, the
# signed note), a few seconds after the stamp. Measured 2026-10-27 over the 276 terminal goals
# that carry both stamps: median 3 s, 205 within 5 s, 240 within 60 s, 18 beyond an hour.
# Sixty seconds covers the close's own bookkeeping; a goal outside it stays flagged.
CLOSE_WRITE_GRACE_SECONDS = 60
_STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")


def _stamp(value: Any) -> Optional[datetime]:
    """The store's naive-UTC `YYYY-MM-DDTHH:MM:SS` stamp, or None when absent or unreadable."""
    m = _STAMP.match(value) if isinstance(value, str) else None
    if not m:
        return None
    try:
        return datetime.strptime(m.group(0), "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None


def progress_note_precedence(goal: Dict[str, Any]) -> Dict[str, Any]:
    """{"older": bool, "why": str} -- is every progress_note block older than the close?

    `older` is True only when a closure statement exists AND nothing was written after the
    close; every other case is False with the reason, so a flag that keeps its tier says why.
    """
    outcome = goal.get("outcome_note")
    if not (isinstance(outcome, str) and outcome.strip()):
        return {"older": False, "why": "no outcome_note: the close left no closure statement "
                                       "for the progress_note to be older than"}
    closed, last = _stamp(goal.get("completed_at")), _stamp(goal.get("last_modified"))
    if closed is None or last is None:
        return {"older": False, "why": "completed_at or last_modified is missing or unreadable: "
                                       "the close cannot be dated against the last write"}
    gap = int((last - closed).total_seconds())
    if gap > CLOSE_WRITE_GRACE_SECONDS:
        return {"older": False, "why": f"last_modified is {gap} s after completed_at: something "
                                       "was written after the close, so the progress_note may "
                                       "hold the newer word"}
    return {"older": True, "why": f"last_modified is {gap:+d} s from completed_at (within "
                                  f"{CLOSE_WRITE_GRACE_SECONDS} s): nothing was written after "
                                  "the close, so every progress_note block is older than the "
                                  "outcome_note"}


# DISCRIMINATORS (). The precedence rule above places a progress_note against the
# close by the record's timestamps and gives up the moment anything is written after the close.
# These four read the NOTE instead and each demotes only the hit it can explain. A demoted hit
# is KEPT (it scores `low`, stays in `fields`, and carries `demoted: <code>`), the close-time
# gate never sees the flag (scan_note does not set it), and a hit the precedence rule already
# demoted is left alone, so exactly one rule owns each hit and the CLI can name which.
#
#   echo          the hit's words sit inside a run of ECHO_MIN_WORDS or more words that also
#                 appear, in order, in the goal's own verification text. A closure that recites
#                 its criterion ("...kept open with a named unmet criterion") is quoting the
#                 criterion, not reporting it unmet. The hit's WHOLE span must be covered, so a
#                 retraction that borrows a criterion's wording but adds its own marker
#                 ("criterion 2 is NOT met") keeps its tier.
#   answered      the hit lies in a dated REOPENED entry that a later-dated CLOSED entry
#                 answers, both in the SAME field. An entry runs from its header line to the next
#                 header of either kind. Days are compared strictly: a same-day pair, an undated
#                 reopen, a reopen with no later closure, and a closure in the OTHER field all
#                 keep their tier, because none of them places the text before the closure. Text
#                 after the CLOSED header belongs to the closure's own entry and is never
#                 demoted: that is where a retraction appended to the note would sit.
#   other-object  a `reopened` hit whose object is another goal ("reopen "), whose
#                 subject is another goal (" was reopened"), or whose subject is an
#                 artifact noun ("a document reopened from the cloud"). This goal's own id
#                 anywhere within 60 characters before or 80 after the verb keeps the tier (a list
#                 such as "reopen g-X and g-<this>" includes this goal), and so do a bare
#                 "reopened", "REOPENED BY g-X" and "reopen this goal". The only artifact noun is
#                 the measured one (document:  and ); add another only from a
#                 measured false positive, whose record you hold.
#   instruction   a `reopen` that opens its sentence or line as "To reopen:" or "To reopen,": an
#                 instruction to a later reader about HOW to undo the close, which says nothing
#                 about whether this goal is done (: the backlog-triage skip note ends
#                 "To reopen: set status back to pending with the update-goal script, ...", and
#                 the 152 rows carrying that one sentence were the lane's whole novel set). Two
#                 anchors, each a way a retraction is NOT shaped: "to" is the first word of its
#                 sentence or line ("had to reopen", "needs to reopen" and "decided to reopen"
#                 keep their tier), and a colon or comma follows the verb at once. It is not a
#                 lookbehind on "to ": that would also drop the infinitive of a genuine
#                 retraction.
#
# WHAT THEY DO NOT CLAIM. Reading prose for who a reopen is about is a heuristic, so every
# pattern is anchored to an explicit id or noun beside the verb: a looser one turns a false
# positive into the dangerous direction, a missed retraction. Left alone on purpose: the
# conditional and negated shapes ("reopen only if it recurs", "nobody reopened them"). They are
# not boilerplate. A conditional states WHEN this goal would be reopened, a judgment about this
# closure (a note can close a goal with an outcome unmet and a "reopen if" trigger standing in
# for the deferral, ), so it is settled per goal through `closure_stands`; on
# 2026-10-30 the ten skipped rows that still read HIGH (9 conditional, 1 negated) all carried
# one. Also left alone: back-references inside a closing entry ("the reopen of 2026-10-22 above
# is answered"), because a retraction can cite an earlier reopen date in the same words; and
# marker slugs. A row such a hit holds at `medium` is the stated limit, not an oversight.
ECHO_MIN_WORDS = 6
DEMOTION_REASONS = {
    "echo": "repeats the goal's own verification wording",
    "answered": "sits in a dated REOPENED entry that a later-dated CLOSED entry answers",
    "other-object": "reopens another goal or an artifact, not this goal",
    "instruction": "tells a later reader how to reopen ('To reopen: ...'), not that this goal "
                   "is reopened",
}
_WORD = re.compile(r"[A-Za-z0-9]+")
_ENTRY_LEAD = r"^[ \t>*#_\[(-]*"
_REOPEN_HEADER = re.compile(
    _ENTRY_LEAD + r"REOPEN(?:ED|ING)?\b[^\n]{0,40}?(\d{4}-\d{2}-\d{2})", re.I | re.M)
_CLOSED_HEADER = re.compile(
    _ENTRY_LEAD + r"(?:RE-?)?CLOSED\b[^\n]{0,20}?(\d{4}-\d{2}-\d{2})", re.I | re.M)
_REF = r"(?:g-\d+-\d+|asp-\d+)"
_OBJECT_AFTER = re.compile(
    r"\s+(?:(?:the|goal|parent|child|sibling|its|that|a|an)\s+){0,2}(" + _REF + r")\b", re.I)
_SUBJECT_BEFORE = re.compile(
    r"\b(" + _REF + r")\s+(?:(?:was|is|were|got|gets|has\s+been|had\s+been|will\s+be|be|been)"
    r"\s+){0,2}$", re.I)
_ARTIFACT_BEFORE = re.compile(
    r"\b(?:a|an|the|that|this|each|every)\s+(?:[A-Za-z0-9_-]+\s+){0,2}document\s+"
    r"(?:(?:was|is|were|got|gets|being|been|has\s+been)\s+)?$", re.I)


# The `instruction` rule (). The lead-in characters are the ones _ENTRY_LEAD allows
# before a dated header; `^` here is the start of the text, because the pattern is searched in
# text[:pos], so a "to" that opens the note and one after a sentence end or a newline both count.
_INSTRUCTION_LEAD = re.compile(r"(?:^|[.!?;\n])[ \t>*#_\[(-]*to[ \t]+$", re.I)
_INSTRUCTION_TAIL = re.compile(r"[ \t]*[:,]")


def _day(text: str) -> Optional[date]:
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        return None


def _verification_grams(goal: Dict[str, Any]) -> Set[Tuple[str, ...]]:
    """Every ECHO_MIN_WORDS-word run in the goal's verification text, as lowercase tuples."""
    verification = goal.get("verification")
    if not verification:
        return set()
    words = [m.group(0).lower() for m in _WORD.finditer(_as_text(verification))]
    return {tuple(words[i:i + ECHO_MIN_WORDS]) for i in range(len(words) - ECHO_MIN_WORDS + 1)}


def _echo_words(text: str, grams: Set[Tuple[str, ...]]) -> List[Tuple[int, int, bool]]:
    """(start, end, in_echo) for every word of `text`; in_echo when the word lies in an
    ECHO_MIN_WORDS-word run that the verification text also contains."""
    words = [(m.group(0).lower(), m.start(), m.end()) for m in _WORD.finditer(text)]
    covered = [False] * len(words)
    for i in range(len(words) - ECHO_MIN_WORDS + 1):
        if tuple(w[0] for w in words[i:i + ECHO_MIN_WORDS]) in grams:
            for j in range(i, i + ECHO_MIN_WORDS):
                covered[j] = True
    return [(s, e, c) for (_w, s, e), c in zip(words, covered)]


def _is_echo(hit: Dict[str, Any], words: List[Tuple[int, int, bool]]) -> bool:
    a, b = hit["pos"], hit["pos"] + len(hit["match"])
    inside = [c for s, e, c in words if s < b and e > a]
    return bool(inside) and all(inside)


def _answered_spans(text: str) -> List[Tuple[int, int]]:
    """Character spans of the dated REOPENED entries in `text` that a later CLOSED header in
    the same text answers (the closure's day is strictly after the reopen's)."""
    heads: List[Tuple[int, str, date]] = []
    for kind, pat in (("reopen", _REOPEN_HEADER), ("closed", _CLOSED_HEADER)):
        for m in pat.finditer(text):
            day = _day(m.group(1))
            if day is not None:
                heads.append((m.start(), kind, day))
    heads.sort()
    spans = []
    for i, (start, kind, day) in enumerate(heads):
        if kind == "reopen" and any(k == "closed" and d > day for _s, k, d in heads[i + 1:]):
            spans.append((start, heads[i + 1][0] if i + 1 < len(heads) else len(text)))
    return spans


def _about_another(text: str, hit: Dict[str, Any], own: str) -> bool:
    """Is this `reopened` hit about another goal or an artifact? False when it names this goal
    or names nothing -- the cases that must keep their tier. This goal's own id anywhere in the
    window around the verb keeps the tier too: "reopen g-X and g-<this>" is a list that
    includes this goal, and the first id alone would call it another goal's."""
    start, end = hit["pos"], hit["pos"] + len(hit["match"])
    before = text[max(0, start - 60):start]
    if own and re.search(r"\b" + re.escape(own) + r"\b", before + text[end:end + 80], re.I):
        return False
    after = _OBJECT_AFTER.match(text, end)
    if after:
        return True
    subject = _SUBJECT_BEFORE.search(before)
    if subject:
        return True
    return bool(_ARTIFACT_BEFORE.search(before))


def _is_instruction(text: str, hit: Dict[str, Any]) -> bool:
    """Is this `reopened` hit the verb of a sentence-initial "To reopen:" / "To reopen,"? That
    tells a later reader how to undo the close and does not say this goal is reopened. False for
    every other infinitive ("had to reopen", "needs to reopen"): the two anchors are listed under
    `instruction` in the DISCRIMINATORS block."""
    return bool(_INSTRUCTION_LEAD.search(text[:hit["pos"]])
                and _INSTRUCTION_TAIL.match(text, hit["pos"] + len(hit["match"])))


def _discriminate(goal: Dict[str, Any], text: str, hits: List[Dict[str, Any]],
                  grams: Set[Tuple[str, ...]]) -> None:
    """Set hit["demoted"] to the code of the first discriminator that explains it. Only
    classify_goal calls this: the close-time gate scores scan_note's own, flag-free output."""
    own = str(goal.get("id") or goal.get("goal_id") or "").lower()
    words = _echo_words(text, grams) if grams else []
    answered = _answered_spans(text)
    for h in hits:
        if h["in_quotes"] or h.get("superseded"):
            continue            # already `low`: a flag here would explain nothing
        if words and _is_echo(h, words):
            h["demoted"] = "echo"
        elif any(a <= h["pos"] < b for a, b in answered):
            h["demoted"] = "answered"
        elif h["label"] == "reopened" and _about_another(text, h, own):
            h["demoted"] = "other-object"
        elif h["label"] == "reopened" and _is_instruction(text, h):
            h["demoted"] = "instruction"


def classify_goal(goal: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """None when the goal is not terminal or has no not-done marker in either note."""
    if (goal.get("status") or "") not in TERMINAL_STATUSES:
        return None
    older = progress_note_precedence(goal)
    per_field = {}
    all_hits: List[Dict[str, Any]] = []
    grams: Optional[Set[Tuple[str, ...]]] = None
    for field in ("outcome_note", "progress_note"):
        raw = goal.get(field)
        hits = scan_note(raw)
        if hits:
            if field == "progress_note" and older["older"]:
                for h in hits:
                    h["superseded"] = True
            if grams is None:
                grams = _verification_grams(goal)
            _discriminate(goal, _as_text(raw), hits, grams)
            per_field[field] = hits
            all_hits.extend(hits)
    if not all_hits:
        return None
    row = {
        "goal_id": goal.get("id"),
        "aspiration_id": goal.get("asp_id") or goal.get("aspiration_id"),
        "status": goal.get("status"),
        "title": (goal.get("title") or "")[:110],
        "confidence": confidence(all_hits),
        "hit_count": len(all_hits),
        "fields": {k: v for k, v in per_field.items()},
    }
    if "progress_note" in per_field:
        row["precedence"] = {"progress_note_older_than_close": older["older"],
                             "why": older["why"],
                             "confidence_without_precedence": confidence(all_hits, precedence=False)}
    demoted = [h for h in all_hits if h.get("demoted")]
    if demoted:
        row["discriminators"] = {
            "demoted_hits": len(demoted),
            "reasons": sorted({h["demoted"] for h in demoted}),
            "confidence_without_discriminators": confidence(all_hits, discriminators=False)}
    return row


# DISPOSITION MEMORY () — REPORT LAYER ONLY.
#
# scan_note / confidence / classify_goal above are ALSO imported by the close-time gate
# (close-review-gate.py), which must never honor a disposition: a closer could quiet its
# own gate by writing one. Only closed-against-own-note-check.py calls the two functions
# below, so a disposition changes how the REPORT labels a flag and never whether a
# closure is gated.
#
# WHY A STRUCTURED FIELD AND NOT A LINE IN THE NOTE. The two note fields are the surface
# this detector scans, so a verdict written into them quotes the marker it dismisses and
# ADDS hits (guard-4649: three reviewers each appended a disposition to one goal, and
# those appendices became 4 of its 8 scored markers). `closure_stands` sits outside the
# scanned text, so writing it cannot add a hit, needs no read-modify-write of a long
# note, and needs no anchored regex that prose could satisfy by accident (guard-6989).
#
# A disposition NEVER hides a flag. The row stays in the report, tagged, and counts in
# `flagged`; it only leaves the `novel` count (the pair-audit seam, ).
CLOSURE_STANDS_FIELD = "closure_stands"
KNOWN_LABELS = frozenset(label for _pat, _strength, label in _MARKERS)


def dispositions(goal: Dict[str, Any]) -> Dict[str, Any]:
    """The usable dispositions on a goal: {"stands": {label: reason}, "ignored": [why, ...]}.

    The field is a dict of marker label -> non-empty reason string. An entry is usable
    only when its label is one this detector emits (KNOWN_LABELS, derived from _MARKERS
    so the vocabulary has one home, guard-1802) and its reason is a non-empty string — a
    disposition with no rationale leaves a reviewer nothing to check. Anything else is
    IGNORED and named in `ignored`, never dropped silently: an adjudication that did not
    take must be visible to whoever wrote it (guard-6989, point 3).
    """
    raw = goal.get(CLOSURE_STANDS_FIELD)
    if raw is None:
        return {"stands": {}, "ignored": []}
    if not isinstance(raw, dict):
        return {"stands": {}, "ignored": [
            f"{CLOSURE_STANDS_FIELD} is a {type(raw).__name__}, not a {{label: reason}} dict"]}
    stands: Dict[str, str] = {}
    ignored: List[str] = []
    for label, reason in raw.items():
        if label not in KNOWN_LABELS:
            ignored.append(f"{CLOSURE_STANDS_FIELD}[{label!r}]: not a marker label "
                           f"(known: {', '.join(sorted(KNOWN_LABELS))})")
        elif not isinstance(reason, str) or not reason.strip():
            ignored.append(f"{CLOSURE_STANDS_FIELD}[{label!r}]: reason must be a non-empty string")
        else:
            stands[label] = reason.strip()
    return {"stands": stands, "ignored": ignored}


def adjudicate(row: Dict[str, Any], stands: Dict[str, str]) -> Dict[str, Any]:
    """What `stands` settles on a classify_goal `row`, and what it leaves.

    `adjudicated` is {label: reason} for labels that have a hit on the row AND a
    disposition. `novel_confidence` is confidence() over the hits NO disposition covers —
    "none" when every hit is covered. Coverage is by label across both note fields:
    narrative that re-quotes a dispositioned marker stays covered, while a DIFFERENT
    label on the same goal stays novel.
    """
    hits = [h for field_hits in row["fields"].values() for h in field_hits]
    covered = {h["label"] for h in hits} & set(stands)
    rest = [h for h in hits if h["label"] not in covered]
    return {"adjudicated": {label: stands[label] for label in sorted(covered)},
            "novel_confidence": confidence(rest)}
