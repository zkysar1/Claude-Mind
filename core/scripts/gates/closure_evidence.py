"""Closure-evidence table: one measured row per verification outcome ().

THE DEFECT. A goal closed on narrative. Measured 2026-09-23 on a worker Body
(g-373-125, a PROD Unblock). Outcome 2 required a unit to land "within 30s of
the POST ... measured live". The note said "landed within ~5s", but the trail
shows the first check ran ~115 s after the POST, plus a `sleep 5`. The same
note cited a session-scratch file as "owncloud push OK". Session scratch is
machine-local (owncloud_sync._EXCLUDE_DIRS holds "sessions"), so no push could
have happened, and the store had no such key. The own-unit verify passed both.
The residual-work gate already catches outcomes a note DEFERS. Nothing caught
outcomes a note CLAIMS MET with no measured value behind them.

THE STRUCTURE (the checklist technique). The closure note carries one row per
verification outcome, and a blank line ends a row:

    OUTCOME <n>: MET - <measured value>. Source: <command + output excerpt |
        path | store key | sha | the two timestamps>
    OUTCOME <n>: NOT MET - <what is missing>; deferred to <goal-id>

<n> indexes goal.verification.outcomes, or outcomes_agent_leg when the note
closes a collaborative goal's agent leg ("agent-leg-complete"). An optional
parenthetical restatement may sit before the colon. The dash may be an em dash.

THE CHECKS ON A MET ROW. Each maps to a measured shape:
  evidence     The row carries a concrete token: a digit, a path, or a
               backticked command. A bare "MET." states a verdict, not a value.
  paths        Every path this box can resolve must exist where a reader would
               look. A governed path (world/, meta/, agents/) is checked in the
               STORE. A framework path, a directory or a machine-local path is
               checked on local disk. A path this box cannot resolve (a product
               repo, another host) is left alone, because a check it cannot run
               is not a refusal.
  store claim  A row that says the evidence is in the store (own-cloud, S3,
               "the store", backend-cat) needs the store to hold it. A
               machine-local path can never satisfy that. Bare "pushed" is not
               a store claim, because it usually means 'git push'.
  timing       A row that answers an outcome carrying a time bound ("within
               30s"), or that states an approximate interval ("~5s"), cites at
               least two distinct timestamps (clock, ISO or epoch).
A row that asserts ABSENCE (removed, deleted, exists: false) is exempt from the
path check: its paths are meant to be gone (guard-2190, polarity).

A NOT MET row on a completed close must say "deferred to <goal-id>", and the
goal it names must be live (g-375-162): still open, in a status of
CARRIER_STATUSES. A parked goal counts here; gates/residual_work.py refuses a
close that leaves what the owner asked for with one. That gate asks only that SOME
carrier in the whole note be live, so one live carrier lifted every row: measured
2026-10-08, a note whose outcome 3 deferred to a completed goal passed it once
outcome 4 named a live one. So each NOT MET row is checked on its own when the
caller passes carrier_status. The goal itself never counts as its own carrier. A
carrier that cannot be looked up is a warning, never a refusal.

A NOT MET row asserts that something is unmet whichever outcome it names, so a
row numbered past the goal's declared outcomes gets the same two checks
(g-115-13725). Measured 2026-10-30: g-382-59 declared one outcome and closed with
"OUTCOME 2: NOT MET ... Residual carried by g-382-111." The loop ran over the
declared outcomes only, so the close passed with one warning, and once g-382-111
closed on unrelated work nothing owned the label edit for 14 h 46 min. A MET row
past the table stays a warning, because nothing says which outcome it evidences.
So does any row past a collaborative goal's agent leg: the user leg waits on a
person, which no goal id can carry.

A STORED NOTE IS FIXED BY APPENDING A ROW. The closure-note writer never
overwrites a note, so a bad row stays on the record (2026-10-08: one
refusal, then 3.5 h without the hand-rebuilt note it asked for). A row headed
"OUTCOME <n> (corrected): ..." that comes LAST for its outcome replaces every
earlier row for it, so goal-field-append.sh can fix one row and leave the rest
of the note alone. remedy_lines() prints that command, and the command that
files a goal for what is left.

It never decides a close by itself. It returns a verdict. The CLI
(closure-evidence-gate.py) picks the note that will land, wires the store, and
owns the refusal, the override and the ledger. One module, one path, for every
agent and every Body: iteration-close.sh do_verify calls it before the status
write, and both the worker (Phase 4a) and the reducer (Phase 5) close through
there (guard-5132).

THE ADVISORY (g-375-52) rides the same path and never refuses. A note that
cites a file under the closer's per-session dir cites evidence no other box can
open, so scratch_citations() names each such paragraph that lacks the lines the
claim rests on, or whose note names no host. See its section at the end.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

# A row header: "OUTCOME 2", an optional "(restatement)", a REQUIRED separator
# (":", an em/en dash, or a spaced hyphen), then the status. Anchored at a line
# start after optional list/quote/bold markers. The separator is what tells a
# row from prose: measured on 182 completed notes, lines like "Outcome 1's
# decision ..." and "OUTCOME 5 RATCHET: ..." were read as rows when it was
# optional, and each became a false "malformed row" refusal.
ROW_RE = re.compile(
    r"^[ \t>*#-]*OUTCOME[ \t]+(\d+)\b\**[ \t]*(?:\([^\n]*?\))?\**"
    r"(?:[ \t]*[:\u2014\u2013]|[ \t]+-[ \t])[ \t]*(.*)$",
    re.IGNORECASE)
STATUS_RE = re.compile(r"^(NOT[ \t-]+MET|UNMET|MET)\b", re.IGNORECASE)
# A row in the MIDDLE of a line (): the space before "OUTCOME 2: MET —".
# Only the plain written form that starts a sentence: capitals, a colon, and a
# separator after the status. Prose that names a row has a word in one of those
# places ("append OUTCOME 2: MET row citing ..."), and must never count as one.
INLINE_ROW_RE = re.compile(
    r"(?<=[.;!?])[ \t]+(?=OUTCOME[ \t]+(\d+):[ \t]+(?:NOT[ \t]+)?MET[ \t]*[-\u2013\u2014:.(])")
DEFERRED_RE = re.compile(r"\bdeferred\s+to\b[^\n]*?\bg-\d{1,4}-\d+\b", re.IGNORECASE)
AGENT_LEG_RE = re.compile(r"\bagent-leg-complete\b", re.IGNORECASE)
# "OUTCOME 4 (corrected): ...". Matched only in the header, before the
# separator, so a row whose TEXT says "(corrected" is not a corrected row.
CORRECTED_RE = re.compile(r"\(\s*corrected\b", re.IGNORECASE)
# A carrier id as a lookup needs it, lettered child kept: -b is a
# different goal from , and a narrower pattern silently looks up the
# parent (guard-2414). aspirations.py GOAL_ID_RE admits the child, and the
# residual-work gate imports this pattern as its own GOAL_ID_RE ().
CARRIER_ID_RE = re.compile(r"\bg-\d{1,4}-\d+\b(?:-[a-z]\b)?")
#: An open goal is committed (somebody is due to do it) or parked, and either holds what a finished
#: goal left open: a parked one is on the record, grooming reads it, and raising it to HIGH commits it.
#: Until 2026-12-26 only pending and in-progress counted, so every leftover had to be committed work
#: on the spot: 134 such goals in the 72 h before that date, 69 of them HIGH.
PARKED = "candidate"
COMMITTED_STATUSES = ("pending", "in-progress", "blocked")
CARRIER_STATUSES = COMMITTED_STATUSES + (PARKED,)

EVIDENCE_RE = re.compile(
    r"\d|[/\\]|`|::|\.(?:py|sh|md|ya?ml|jsonl?|java|kts?|ts|js|lua|txt|log|toml)\b",
    re.IGNORECASE)
# : an explicit source citation ("Source: <command|path|sha>") keeps a
# row passing when its figure also appears in the outcome it answers. The DO of
#  names exactly that case: "Keep passing a row that quotes a figure
# with a source even when the figure also appears in the outcome."
SOURCE_MARKER_RE = re.compile(r"\bsource\s*[:—-]", re.IGNORECASE)


def _strip_outcome_text(body: str, outcome_text: str) -> str:
    """`body` with every verbatim (case-insensitive, whitespace-flexible)
    occurrence of `outcome_text` masked out, so the concrete-token test counts
    only what the row ADDS to its outcome (g-115-15288).

    MEASURED 2026-11-18 on g-378-15163's close: a row that restates its outcome
    passes while it carries the outcome's own figures (t=0, 13, 95), and the
    same row reworded without those digits is refused — the figures the outcome
    supplies were what turned a refusal into a pass. Reproduced on this box
    2026-12-13. Masking the outcome's own text first makes the restatement
    state the verdict it restates, not a measured value."""
    if not outcome_text or not body:
        return body
    words = [re.escape(w) for w in outcome_text.split()]
    if not words:
        return body
    pat = re.compile(r"\s+".join(words), re.IGNORECASE)
    return pat.sub(lambda m: " " * len(m.group(0)), body)
STORE_CLAIM_RE = re.compile(
    r"\b(?:own-?cloud|s3|backend-cat|the\s+store|store\s+(?:copy|key|object)|"
    r"in\s+store|uploaded|synced)\b", re.IGNORECASE)
ABSENCE_RE = re.compile(
    r"\b(?:removed|deleted|gone|absent|no\s+longer|does\s+not\s+exist|"
    r"doesn'?t\s+exist|not\s+found|no\s+such\s+file|retired|renamed|moved)\b|"
    r"exists:\s*false", re.IGNORECASE)

_UNIT = r"(?:ms|milliseconds?|s|secs?|seconds?|m|mins?|minutes?|h|hrs?|hours?)"
TIME_BOUND_RE = re.compile(
    r"\b(?:within|under|less\s+than|no\s+more\s+than|at\s+most|in)\s*[<~]?\s*"
    r"\d+(?:\.\d+)?\s*" + _UNIT + r"\b|[<\u2264]=?\s*\d+(?:\.\d+)?\s*" + _UNIT + r"\b",
    re.IGNORECASE)
APPROX_INTERVAL_RE = re.compile(
    r"(?:~|\u2248|\babout\s+|\bapprox(?:\.|imately)?\s+|\broughly\s+|\baround\s+)"
    r"\s*\d+(?:\.\d+)?\s*" + _UNIT + r"\b", re.IGNORECASE)
ISO_TS_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?")
# : the audit's `internal` contradiction kind — a closing note that says the
# outcome is NOT MET / NOT DONE / NOT PROVEN somewhere while a row is headed MET. Measured
# over the audit's 817 rows: catches 19.7% of contradicted rows but fires on 23.2% of
# supported ones (a note that honestly reports a partial sub-clause), so this is an
# ADVISORY that surfaces the conflict, never a refusal (world/audit-reports/).
NEG_CUE_RE = re.compile(
    r"\b(?:remain[s]?|still)\s+NOT\s+MET\b|NOT\s+MET\s+as\s+of\b|"
    r"NOT\s+(?:DONE|PROVEN|ESTABLISHED|CHECKED|VERIFIED)\b", re.IGNORECASE)
CLOCK_TS_RE = re.compile(r"(?<![\d:])\d{1,2}:\d{2}:\d{2}(?:\.\d+)?Z?(?![\d:])")
EPOCH_TS_RE = re.compile(r"(?<![\w.])1\d{9}(?:\d{3})?(?:\.\d+)?(?!\w)")

URL_RE = re.compile(r"\b[a-z][a-z0-9+.-]*://\S+", re.IGNORECASE)
PATH_RE = re.compile(r"(?:[A-Za-z]:)?[\\/]?(?:[\w.$<>{}~*+-]+[\\/])+[\w.$<>{}~*+-]*")
_PLACEHOLDER = ("...", "\u2026", "<", ">", "{", "}", "$", "*", "~")
FRAMEWORK_PREFIXES = ("core/", ".claude/", "mind_api/")


# ─── the close path's owed deferrals () ───────────────────────
#
# THE SURVIVING GAP. The carrier-side gate (gates.deferred_outcomes, )
# refuses a carrier's status=completed while its deferred_outcomes holds an entry
# with no disposition, and the append writer (goal-deferred-outcome-append.sh)
# lands one entry under the carrier's lock — but nothing ever ran either on the
# DEFERRING side's close. Measured 2026-12-11 (scratch/census-defer-entries.json):
# of 550 completed closes, 30 carry a deferring NOT MET row, and 54 of 69
# carrier/entry pairs hold NO entry at all — the entry is never written in
# practice. The close is honest about the gap (the closure-evidence table reads
# the row, ), and the carrier is never told, so the residual stays
# owned in prose only (guard-7753). The fix writes it on the close path (append
# form, under the carrier's lock) instead of widening the refusal surface: the
# broad "deferred to" regex measured 100% false-positive as a gate predicate
# (step 16 census), so the enumeration reads the SAME structural rows the gate
# reads, and the carrier-side gate stays the enforcement.

#: The outcome text the entry carries is capped so a carrier list stays scannable
#: (gates.deferred_outcomes.EXCERPT is the refusal's own cap; the entry keeps more).
ENTRY_TEXT_MAX = 200


def compose_append_entry(goal: dict, row_n: int, outcome_text: str,
                         carrier_ids: List[str], *, at: Optional[str] = None,
                         by: Optional[str] = None) -> Optional[Dict]:
    """The append-form deferred_outcomes entry for one deferring row, or None when
    the row defers to nothing outside this goal.

    The row's text after its status word (trimmed) is the entry text, capped at
    ENTRY_TEXT_MAX. The entry carries no answer keys: it is a new obligation, and
    the carrier's closer sets those (gates.deferred_outcomes.append_problems)."""
    own_id = str(goal.get("id") or "").lower()
    carriers = [gid for gid in carrier_ids if gid.lower() != own_id]
    if not carriers:
        return None
    text = (outcome_text or "").strip()
    # The row's text runs from its status word; the separator (em dash) belongs to
    # the header, so the entry text starts after it.
    text = text.lstrip("-–— \t")
    if len(text) > ENTRY_TEXT_MAX:
        text = text[:ENTRY_TEXT_MAX].rstrip() + "…"
    # REQUIRED_KEYS are non-blank at append time (deferred_outcomes.append_problems),
    # so a default is a value, never an empty string: naive UTC and the acting agent.
    at = at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    by = by or os.environ.get("MIND_AGENT") or "unknown"
    return {"append": {
        "from_goal": str(goal.get("id") or ""),
        "outcome_index": row_n,
        "text": text,
        "deferred_at": at,
        "deferred_by": by,
    }}


def owed_deferral_pairs(goal: dict, note: str) -> List[Tuple[List[str], Dict]]:
    """The (carrier ids, append-form entry) pairs the close of `goal` owes: one per
    NOT MET row that defers to a goal outside itself. The ids are every goal the row
    names, in its order; gates.residual_work.hand_over, which has the queue, picks the
    one the entry lands under. The entry is {"append": <entry>} — the shape the write
    path composes under the carrier's lock.

    The enumeration reads the same rows the gate reads (parse_rows: a corrected
    row supersedes its earlier ones; a malformed row owes nothing — its text
    cannot be read), the same carrier grammar (DEFERRED_RE + deferred_carriers),
    and the same live set. A row that defers only to the goal itself owes nothing
    (the goal never counts as its own carrier, guard-375-162). A deferring row
    whose carrier cannot be confirmed live is still enumerated: the gate's
    liveness refusal already owns that case, and this enumeration must not widen
    it."""
    parsed = parse_rows(note)
    own_id = str(goal.get("id") or "").lower()
    pairs: List[Tuple[List[str], Dict]] = []
    for row in parsed["rows"]:
        if row["status"] != "NOT MET":
            continue
        carriers = [gid for gid in deferred_carriers(row["text"]) if gid.lower() != own_id]
        if not carriers:
            continue
        entry = compose_append_entry(goal, row["n"], row["text"], carriers)
        if entry is not None:
            pairs.append((carriers, entry))
    return pairs


def owed_deferrals(goal: dict, note: str) -> List[Dict]:
    """The append-form entries the close of `goal` owes its carriers: one per NOT
    MET row that defers to a goal outside itself. Each is {"append": <entry>} —
    the shape the write path composes under the carrier's lock.

    Thin view over owed_deferral_pairs() for callers (and the gate's tests) that
    want the entries without the carrier ids. The write path uses
    owed_deferral_pairs() so it can resolve each entry under its carrier's lock."""
    return [entry for _carriers, entry in owed_deferral_pairs(goal, note)]


# ─── parsing ──────────────────────────────────────────────────────────────

#: The line that signs a worker Body's note, as _body_stamp.stamp_line writes it:
#: "Auto-signed: alpha worker Body 5af0e4c1, hostname box-04." Every note writer
#: puts it after the text, so it can follow a row directly.
SIGNATURE_PREFIX = "Auto-signed:"


def _ends_row(line: str) -> bool:
    """A blank line, goal-field-append.sh's sentinel "[appended:<marker>]" (by
    that script's own predicate, is_block_boundary), or a Body's signature. The
    last two are not part of the row above them: their digits (a marker, a sid,
    a host) would otherwise pass a MET row's evidence check."""
    return (not line.strip() or line.startswith(SIGNATURE_PREFIX)
            or (line.startswith("[appended:") and line.rstrip().endswith("]")))


def _in_quotes(before: str) -> bool:
    """Whether the text that ends here has a double quote or a backtick still open."""
    return bool(before.count('"') % 2 or before.count("`") % 2
                or before.rfind("\u201c") > before.rfind("\u201d"))


def _row_lines(note: str) -> List[str]:
    """The note's lines, each row that stands in the middle of a line put on its own.

    Measured 2026-12-22 (g-386-07): a closure note held its two rows on ONE line, so
    the gate read the first, said the second outcome had no row, and refused six
    closes. Only an outcome with no header at a line start is looked for inside a
    line, so a table that is already complete reads as it always did. A quoted row
    is a quotation: neither the line nor the note may have a quote open there."""
    lines = (note or "").splitlines()
    have = {m.group(1) for m in map(ROW_RE.match, lines) if m}
    out: List[str] = []
    for i, line in enumerate(lines):
        start = 0
        for m in INLINE_ROW_RE.finditer(line):
            before = line[:m.start()]
            if (m.group(1) in have or _in_quotes(before)
                    or _in_quotes("\n".join(lines[:i] + [before]))):
                continue
            out.append(line[start:m.start()])
            start = m.end()
        out.append(line[start:])
    return out


def parse_rows(note: str) -> Dict[str, list]:
    """Split a note into outcome rows (the lines are _row_lines'). A row runs from its
    header to the next header or the first line that _ends_row(). `malformed` holds headers whose
    status is neither MET nor NOT MET: a PASS or a DONE must not slip past as a
    row this gate silently declines to check (sig-40, the weaker-predicate trap).

    A corrected row that comes LAST for its outcome supersedes every earlier
    entry for that outcome, malformed ones included. Those move to `superseded`,
    so every reader of `rows` sees the table as corrected (g-375-162). So does a
    released pass's row, for an outcome the closing summary written above its
    block states itself (g-378-19617, _released_history_lines)."""
    rows: List[dict] = []
    malformed: List[dict] = []
    order: List[dict] = []
    cur: Optional[dict] = None
    lines = _row_lines(note)
    released = _released_history_lines(lines)
    for i, line in enumerate(lines):
        m = ROW_RE.match(line)
        if m:
            rest = m.group(2).lstrip("*_ \t:\u2014\u2013-")
            sm = STATUS_RE.match(rest)
            if not sm:
                malformed.append({"n": int(m.group(1)), "header": line.strip()[:160], "span": [i],
                                  "released": i in released})
                order.append(malformed[-1])
                cur = None
                continue
            status = "MET" if sm.group(1).upper() == "MET" else "NOT MET"
            cur = {"n": int(m.group(1)), "status": status, "span": [i],
                   "corrected": bool(CORRECTED_RE.search(line[:m.start(2)])),
                   "header": line.strip(), "text": rest[sm.end():], "released": i in released}
            rows.append(cur)
            order.append(cur)
        elif _ends_row(line):
            cur = None
        elif cur is not None:
            cur["text"] += "\n" + line
            cur["span"].append(i)
    restated = {e["n"] for e in order if not e["released"]}
    history = {id(e) for e in order if e["released"] and e["n"] in restated}
    last = {e["n"]: e for e in order if id(e) not in history}
    superseded = [e for e in order if id(e) in history
                  or (last[e["n"]] is not e and last[e["n"]].get("corrected"))]
    gone = {id(e) for e in superseded}
    return {"rows": [r for r in rows if id(r) not in gone],
            "malformed": [m for m in malformed if id(m) not in gone],
            "superseded": superseded}


# ─── a note that says the goal it closes is still open () ──────
#
# THE DEFECT. Twice in two days a worker Body ended the owner's billing goal
#  with a closure note that said, in its own words, that the goal was
# still open. 2026-11-14 03:28Z, one Body, --status skipped: "OUTCOME 6: NOT MET -
# the goal  itself remains open (status=in-progress) and the claim was
# released by design of the loop". 2026-11-15 10:29Z, another Body, --status completed,
# with that same note still on the record. The evidence table passed the
# completed close: outcome 1 read MET with a digit in it, outcome 2 deferred to a
# live goal, and rows 3 to 6 index past the goal's two outcomes, which the table
# check never reads. A close cannot record a goal as finished, or as abandoned,
# while the note it lands says the goal is still open: that is a RELEASE.
#
# WHAT COUNTS. The subject is THIS goal: "this goal", "the goal", its own id, each
# optionally followed by "itself" or "'s own <word>". The predicate is an open
# state: "remains open", "is still in progress", "has not begun". Another goal
# staying open is the normal shape of a deferral and is not matched; nor is an
# id that only starts with this one (, -b).
#
# POLARITY (guard-4049). A prose scan reads a quoted phrase as asserted, so text
# in double quotes is dropped before matching. So is history: every block the
# released path appended (each says, correctly at the time, that the goal stayed
# open), and every row that a later "(corrected)" row supersedes (rb-100137). Any
# other stale sentence is read; the refusal says how to replace or correct it.
_OPEN_STATE = (
    r"(?:remains?|stays?|is\s+(?:still|left)|was\s+left|still)\s+"
    r"(?:open|in[ -]progress|pending|unfinished|undone|incomplete|"
    r"not\s+(?:yet\s+)?(?:done|complete[d]?|finished|started|begun))"
    r"|(?:has|had)\s+not\s+(?:yet\s+)?(?:begun|started|been\s+(?:started|done|completed))")
_QUOTED_RE = re.compile(r'"[^"\n]{0,600}"|\u201c[^\u201d\n]{0,600}\u201d')


def _open_claim_re(goal_id: str) -> "re.Pattern[str]":
    # No boundary after the id: the whitespace that must follow it already keeps
    #  and -b out (a mutant that added one survived the tests).
    own = re.escape(goal_id) if goal_id else ""
    subject = r"(?:this|the)\s+goal" + (r"(?:\s+" + own + r")?" if own else "")
    if own:
        subject = r"(?:" + subject + r"|" + own + r")"
    subject += r"(?:\s+itself)?(?:'s\s+own\s+[a-z]+)?"
    return re.compile(r"\b" + subject + r"\s*,?\s+(?:" + _OPEN_STATE + r")\b", re.IGNORECASE)


def _drop_superseded(note: str) -> str:
    """The note without the rows that parse_rows calls superseded, so its readers agree on
    which rows stand."""
    gone = {i for e in parse_rows(note)["superseded"] for i in e["span"]}
    return "\n".join(line for i, line in enumerate(_row_lines(note)) if i not in gone)


#: The marker iteration-close's released path (_verify_released, ) puts on
#: the summary it appends to outcome_note: "[appended:released-<sha1[:12]>]".
RELEASE_SENTINEL = "[appended:released-"

#: The line closure-evidence-write.sh puts under a closing summary that it writes above
#: release notes (). The words after the timestamp are the release markers it
#: was written over, so a release appended later is not history:
#: "[appended:closure-evidence-close-<ts> released-<a> released-<b>]".
CLOSING_SENTINEL = "[appended:closure-evidence-close-"


def _released_history_lines(lines: List[str]) -> set:
    """Line indices of the release blocks that a closing summary was written over."""
    over = {w for ln in lines if ln.startswith(CLOSING_SENTINEL) and ln.rstrip().endswith("]")
            for w in ln.rstrip()[:-1].split()[1:]}
    out: set = set()
    start = 0
    for i, ln in enumerate(lines):
        if ln.startswith("[appended:") and ln.rstrip().endswith("]"):
            if ln.rstrip()[len("[appended:"):-1] in over:
                out.update(range(start, i + 1))
            start = i + 1
    return out


def release_only_note(note: str) -> bool:
    """True when every block of the note is a released pass's summary ():
    nobody has written a closing summary or anything else beside them.

    A block ends at its sentinel line but starts only where the last one ended, so
    text written with no sentinel of its own (a whole-field write, then a release)
    reads as part of the release block below it. The released path's marker is the
    sha1 of the summary it appended (iteration-close _verify_released), so each
    block must hash to its own marker. A block that does not is not a release
    summary alone, and the note stays under never-clobber."""
    block: List[str] = []
    found = False
    for line in (note or "").split("\n"):
        if not (line.startswith("[appended:") and line.rstrip().endswith("]")):
            block.append(line)
            continue
        if not (line.startswith(RELEASE_SENTINEL)
                and _hashes_to(block, line.rstrip()[len(RELEASE_SENTINEL):-1])):
            return False
        block, found = [], True
    return found and not "\n".join(block).strip()


def _hashes_to(block: List[str], marker: str) -> bool:
    """Whether the block is exactly the summary the released path hashed into
    `marker`. The stored block may end in the Body's signature line, which the
    hash predates."""
    body = "\n".join(block).strip("\n")
    forms = [body]
    head, _, tail = body.rpartition("\n")
    if tail.startswith(SIGNATURE_PREFIX):
        forms.append(head.rstrip("\n"))
    return any(hashlib.sha1(f.encode("utf-8")).hexdigest()[:12] == marker for f in forms)


def _drop_release_blocks(note: str) -> str:
    """The note without the blocks the released path appended. Each one is the
    summary of a pass that ended unfinished and said so, which is history once a
    later pass closes the goal: measured on g-374-876, completed 2026-11-12 with
    four MET rows below two release summaries reading "the goal stays open".
    A block ends at its sentinel line, the boundary goal-field-append.py splits on."""
    out: List[str] = []
    buf: List[str] = []
    for line in (note or "").split("\n"):
        buf.append(line)
        if line.startswith("[appended:") and line.rstrip().endswith("]"):
            if not line.startswith(RELEASE_SENTINEL):
                out.extend(buf)
            buf = []
    out.extend(buf)
    return "\n".join(out)


def standing_note(note: str) -> Tuple[str, str]:
    """(the note as it stands, its history), for a reader that judges what a close claims now
    (g-378-19768). Measured on the 123 zakcode closes the re-read hold covered 2026-12-20..22:
    24 notes still carried a replaced row or an earlier pass's release summary, the reader
    doubted that text too, and 15 of those 24 closers had to answer a doubt with a quote,
    against 28 of the other 99.

    A row that a corrected row or a closing summary replaces is dropped, since its replacement says
    it again. A released pass's block is history when every row that stands comes after it, or when a closing
    summary was written over it (_released_history_lines) and no standing row is inside it. A release
    later than a standing row is the newer word, and stays. A note with neither comes back as it was."""
    now = _drop_superseded(note) if parse_rows(note)["superseded"] else (note or "")
    lines, stand = _row_lines(now), [r["span"][0] for r in parse_rows(now)["rows"]]
    over = _released_history_lines(lines)
    out: List[str] = []
    history: List[str] = []
    start = 0
    for i, line in enumerate(lines):
        if line.startswith("[appended:") and line.rstrip().endswith("]"):
            old = line.startswith(RELEASE_SENTINEL) and (
                all(n > i for n in stand) or (i in over and not any(start <= n <= i for n in stand)))
            (history if old else out).extend(lines[start:i + 1])
            start = i + 1
    if not history:
        return now, ""
    return "\n".join(out + lines[start:]), "\n".join(history)


def open_claims(note: str, goal_id: str) -> List[dict]:
    """Each place the note says this goal is still open: {"match", "context"}."""
    text = _QUOTED_RE.sub(" ", _drop_superseded(_drop_release_blocks(note)))
    hits: List[dict] = []
    for m in _open_claim_re(goal_id).finditer(text):
        s, e = max(0, m.start() - 70), min(len(text), m.end() + 70)
        hits.append({"match": " ".join(m.group(0).split()),
                     "context": " ".join(text[s:e].split())})
    return hits


def open_claim_text(goal_id: str, status: str, claims: List[dict], note_source: str,
                    stored: bool = False, source: str = "world") -> str:
    """The refusal for a close whose note says the goal is still open. The
    release comes first: it is the honest status for a pass that did not finish
    the goal (guard-6805), so it is the line a closer should act on."""
    lines = [f"closure-evidence-gate: REFUSED. {goal_id} status was NOT changed: the note this "
             f"close would land says the goal itself is still open, so the goal cannot be "
             f"recorded as {status} (g-115-14972):"]
    lines += [f"  - \"{h['match']}\" in: ...{h['context']}..." for h in claims[:4]]
    lines.append(f"  Note checked: {note_source}.")
    lines.append("  If the goal is NOT finished, release it instead, so the next pass resumes it. "
                 "This appends your summary and releases the claim through aspirations-release.sh:")
    lines.append(f"bash core/scripts/iteration-close.sh --phase verify --goal {goal_id} --status "
                 f"released --source {source} --outcome <deep|routine> --summary \"<what this "
                 f"pass did and what is left>\"")
    if stored:
        lines.append("  If the goal IS finished and that line is stale (an earlier pass wrote it), "
                     "replace the note: re-run this close with --outcome-note-file <a note that "
                     "does not say the goal is open>. A row the line sits in can instead be "
                     "superseded by appending \"OUTCOME <n> (corrected): ...\".")
    else:
        lines.append("  If the goal IS finished, re-run this close with a note that does not say "
                     "the goal is open.")
    lines.append("  Text in double quotes is not read, so a note may quote another one. For a "
                 "false refusal, add --override-closure-evidence \"<why>\" (audited).")
    return "\n".join(lines)


def deferred_carriers(text: str) -> List[str]:
    """The goal ids a row's "deferred to" names, in order: every id from that
    phrase to the end of the line its first id is on. [] without the phrase."""
    m = DEFERRED_RE.search(text)
    if not m:
        return []
    end = text.find("\n", m.end())
    out: List[str] = []
    for gid in CARRIER_ID_RE.findall(text[m.start():end if end >= 0 else len(text)].lower()):
        if gid not in out:
            out.append(gid)
    return out


def required_outcomes(goal: dict, note: str) -> Tuple[List[str], str]:
    """The outcomes this close must evidence, and which field they came from."""
    ver = goal.get("verification") or {}
    leg = ver.get("outcomes_agent_leg") or []
    if leg and "user" in (goal.get("participants") or []) and AGENT_LEG_RE.search(note or ""):
        return [_outcome_text(o) for o in leg], "outcomes_agent_leg"
    return [_outcome_text(o) for o in (ver.get("outcomes") or [])], "outcomes"


def _outcome_text(o) -> str:
    if isinstance(o, dict):
        return str(o.get("description") or o.get("text") or o.get("outcome") or o)
    return str(o)


def timestamps(text: str) -> List[str]:
    """Distinct timestamps in `text`: ISO, then clock, then epoch. Each match is
    masked before the next pattern runs, so an ISO stamp never counts twice."""
    found: List[str] = []
    for rx in (ISO_TS_RE, CLOCK_TS_RE, EPOCH_TS_RE):
        for m in rx.finditer(text):
            if m.group(0) not in found:
                found.append(m.group(0))
        text = rx.sub(lambda m: " " * len(m.group(0)), text)
    return found


def path_tokens(text: str) -> List[str]:
    """Concrete path-like tokens: URLs dropped, line/test suffixes and edge
    punctuation stripped, and placeholders (<agent>, $S, ..., *) skipped."""
    text = URL_RE.sub(" ", text)
    out: List[str] = []
    for m in PATH_RE.finditer(text):
        # A leading dot belongs to the path. strip() removed it, so ".claude/..."
        # became "claude/...", matched no FRAMEWORK_PREFIXES entry, and was never
        # checked, while "core/..." was.
        tok = m.group(0).lstrip(",;:)]}'\"!?").rstrip(".,;:)]}'\"!?")
        tok = re.sub(r"(?:::[\w\[\]-]+|#L\d+(?:-L?\d+)?|:\d+(?:[-:]\d+)*)$", "", tok)
        tok = tok.rstrip(".,;:")
        if len(tok.replace("/", "").replace("\\", "")) < 2 or any(p in tok for p in _PLACEHOLDER):
            continue
        if tok not in out:
            out.append(tok)
    return out


# ─── path classification ──────────────────────────────────────────────────

def _norm(p) -> str:
    return os.path.normcase(os.path.normpath(str(p))).replace("\\", "/")


def _under(p: Path, root: Optional[Path]) -> bool:
    if root is None:
        return False
    a, r = _norm(p), _norm(root).rstrip("/")
    return a == r or a.startswith(r + "/")


def classify(token: str, roots: Dict[str, Optional[Path]]) -> Tuple[str, Optional[Path]]:
    """-> ("governed" | "framework" | "unverifiable", absolute path or None).
    roots: project, world, meta, agents; "msys" true on a Windows box, where a
    /c/... path means C:/...  Governed roots are tried before the project root,
    because world/, meta/ and agents/ may sit inside it."""
    t = token.replace("\\", "/")
    if roots.get("msys") and re.match(r"^/[A-Za-z]/", t):
        t = t[1].upper() + ":" + t[2:]
    for prefix, key in (("world/", "world"), ("meta/", "meta"), ("agents/", "agents")):
        if t.startswith(prefix):
            base = roots.get(key)
            return ("governed", Path(base) / t[len(prefix):]) if base else ("unverifiable", None)
    if t.startswith(FRAMEWORK_PREFIXES):
        return "framework", Path(roots["project"]) / t
    # Absolute by the STRING, not Path.is_absolute(): on Windows a "/opt/..."
    # path has no drive and reads as relative, which misfiled a Linux Body's
    # governed path as unverifiable when checked from a Windows box.
    if t.startswith("/") or re.match(r"^[A-Za-z]:/", t):
        p = Path(t)
        for key in ("world", "meta", "agents"):
            if _under(p, roots.get(key)):
                return "governed", p
        if _under(p, roots.get("project")):
            return "framework", p
    return "unverifiable", None


def _local_probe(path: Path, kind: str) -> dict:
    """Default probe: local disk only (the LocalBackend view, where the store
    IS the disk). The CLI replaces it with a store-aware one."""
    exists = path.exists()
    return {"local": exists, "store": exists, "machine_local": False,
            "is_dir": path.is_dir()}


# ─── the verdict ──────────────────────────────────────────────────────────

def _check_paths(text: str, roots, probe, cache) -> Tuple[List[str], List[str]]:
    problems: List[str] = []
    warnings: List[str] = []
    store_claim = bool(STORE_CLAIM_RE.search(text))
    absence = bool(ABSENCE_RE.search(text))
    for tok in path_tokens(text):
        kind, p = classify(tok, roots)
        if kind == "unverifiable" or p is None:
            continue
        key = (_norm(p), kind)
        if key not in cache:
            try:
                cache[key] = probe(p, kind)
            except Exception as e:  # our own fault: never a refusal (guard-142)
                cache[key] = {"error": str(e)}
        info = cache[key]
        if "error" in info:
            warnings.append(f"{tok}: could not be probed ({info['error'][:80]})")
            continue
        miss = None
        if kind == "framework" or info.get("is_dir") or tok.endswith("/"):
            if not info.get("local"):
                miss = f"{tok} does not exist on this box"
        elif info.get("machine_local"):
            if store_claim:
                miss = (f"{tok} is machine-local (session scratch, temp, .history), so the "
                        f"store never receives it. The row's store claim cannot be true")
            elif not info.get("local"):
                miss = f"{tok} does not exist on this box"
        elif info.get("store") is True:
            pass
        elif info.get("store") is False:
            if not info.get("local"):
                miss = f"{tok} is in neither the store nor this box"
            elif store_claim:
                miss = f"{tok} is only on this box. The store does not hold it, but the row says it does"
            else:
                warnings.append(f"{tok} is only on this box (not in the store yet)")
        elif not info.get("local"):
            warnings.append(f"{tok}: store unreadable and not on this box")
        if miss:
            if absence:
                warnings.append(f"{miss} (row asserts absence, not refused)")
            else:
                problems.append(miss)
    return problems, warnings

# ─── quoted values: do they occur in the files the row cites () ──
#
# THE GAP: the path check proves a cited file EXISTS and the interval check counts timestamps, and
# neither reads the file.  (2026-11-03) passed the gate with three wrong clock times in its
# note. A value the row quotes that occurs in no cited file is a warning, never a refusal: a row may
# quote a value from a command's output or from a cited file this box cannot read, and a refusal there
# would be a false block. When no cited file is readable there is nothing to compare, so the check says
# nothing (a warning on every such row would be banner text, guard-5999).
QUOTED_CLOCK_RE = re.compile(r"(?<![\d:])(\d{1,2}:\d{2}:\d{2})(?:\.\d+)?Z?(?![\d:])")
QUOTED_BYTES_RE = re.compile(r"(?<![\w.,])(\d{1,3}(?:,\d{3})+|\d{4,})\s*(?:bytes?|B)\b")
QUOTED_SHA_RE = re.compile(r"(?<![\w/.-])([0-9a-f]{7,64})(?![\w/-])")
#: Cited files larger than this are skipped, so one huge log cannot slow the gate.
QUOTED_READ_MAX_BYTES = 8 * 1024 * 1024


def quoted_values(text: str) -> List[Tuple[str, str]]:
    """(kind, value) for each clock time, byte count and sha prefix `text` quotes. A sha prefix must hold
    a digit and a letter, so a plain word or number is never read as one."""
    text = URL_RE.sub(" ", text)
    out: List[Tuple[str, str]] = []
    for m in QUOTED_CLOCK_RE.finditer(text):
        hh, rest = m.group(1).split(":", 1)
        out.append(("time", hh.zfill(2) + ":" + rest))
    for m in QUOTED_BYTES_RE.finditer(text):
        out.append(("byte count", m.group(1).replace(",", "")))
    for m in QUOTED_SHA_RE.finditer(text):
        v = m.group(1)
        if re.search(r"\d", v) and re.search(r"[a-f]", v):
            out.append(("sha prefix", v.lower()))
    seen: List[Tuple[str, str]] = []
    for q in out:
        if q not in seen:
            seen.append(q)
    return seen


def _check_quoted_values(text: str, roots, probe, cache) -> List[str]:
    """Warnings for each value the row quotes that occurs in none of its cited files. Reads only the
    files the row cites that are on this box; says nothing when it read none."""
    wanted = quoted_values(text)
    if not wanted:
        return []
    blobs: List[str] = []
    for tok in path_tokens(text):
        kind, p = classify(tok, roots)
        if kind == "unverifiable" or p is None:
            continue
        try:
            info = cache.get((_norm(p), kind)) or probe(p, kind)
            if info.get("error") or info.get("is_dir") or tok.endswith("/") or not info.get("local"):
                continue
            if p.stat().st_size > QUOTED_READ_MAX_BYTES:
                continue
            raw = p.read_text(encoding="utf-8", errors="replace")
        except Exception:  # unreadable is not a finding
            continue
        blobs.append(raw.lower())
    if not blobs:
        return []
    joined = "\n".join(blobs)
    plain = re.sub(r"(?<=\d),(?=\d{3})", "", joined)
    warnings: List[str] = []
    for kind, v in wanted:
        needle = v.lstrip("0") if kind == "time" else v
        if needle not in joined and needle not in plain:
            warnings.append(f"quotes a {kind} {v} that occurs in none of the {len(blobs)} cited "
                            f"file(s) read. Re-read the cited file and quote what it holds")
    return warnings


def _check_carriers(body: str, own_id: str,
                    carrier_status: Callable[[str], Optional[str]]) -> Tuple[Optional[str], List[str]]:
    """-> (problem or None, warnings) for one NOT MET row's deferral. It refuses
    only when every goal the row defers to was looked up and none is live: a
    lookup that raised leaves the row unknown, and unknown is a warning."""
    named: List[str] = []
    failed: List[str] = []
    for gid in deferred_carriers(body):
        if gid == own_id:
            named.append(f"{gid} (this goal)")
            continue
        try:
            status = carrier_status(gid)
        except Exception as e:
            failed.append(f"{gid} ({str(e)[:80]})")
            continue
        if status in CARRIER_STATUSES:
            return None, []
        named.append(f"{gid} ({status or 'not found'})")
    if failed:
        return None, [f"carrier lookup failed, so its liveness is unchecked: {'; '.join(failed)}"]
    if not named:
        return None, []
    return (f"it defers to {', '.join(named)}, and none of them is live (still open; parked "
            f"counts), so nothing owns this gap. Name a live goal that does"), []


def _check_not_met(body: str, own_id: str,
                   carrier_status: Optional[Callable[[str], Optional[str]]]
                   ) -> Tuple[Optional[str], List[str]]:
    """-> (problem or None, warnings) for one NOT MET row. It must say "deferred to
    <goal-id>", and when the caller can look carriers up, one of them must be live.
    A row inside the declared outcomes and one past them are read the same way."""
    if not DEFERRED_RE.search(body):
        return ("a NOT MET row on a completed close must say \"deferred to <goal-id>\" "
                "so the residual-work gate can require that goal to be live"), []
    if carrier_status is None:
        return None, []
    return _check_carriers(body, own_id, carrier_status)


def evaluate(goal: dict, note: str, *,
             roots: Optional[Dict[str, Optional[Path]]] = None,
             probe: Optional[Callable[[Path, str], dict]] = None,
             carrier_status: Optional[Callable[[str], Optional[str]]] = None) -> dict:
    """Verdict for closing `goal` as completed with `note` as its closure note.

    decision: "noop" (nothing to evidence), "pass", or "block". Problems are
    per-row strings the refusal prints verbatim; warnings never refuse.
    carrier_status(goal_id) returns that goal's status, or None when no goal has
    the id, and may raise when it cannot look. Without it no carrier is looked
    up. `fix` lists each outcome the closer has to change, for remedy_lines().
    A NOT MET row numbered past the declared outcomes is checked like the rest
    (g-115-13725), except past a collaborative goal's agent leg."""
    if goal.get("recurring"):
        return {"decision": "noop", "reason": "recurring goal (closes through complete-by, "
                "never status=completed)", "problems": [], "warnings": [], "rows": []}
    outcomes, field = required_outcomes(goal, note)
    if not outcomes:
        return {"decision": "noop", "reason": f"no {field} to evidence",
                "problems": [], "warnings": [], "rows": []}
    roots = roots or {"project": Path.cwd()}
    probe = probe or _local_probe
    parsed = parse_rows(note)
    problems: List[str] = []
    warnings: List[str] = []
    rows_out: List[dict] = []
    cache: dict = {}
    fix: Dict[int, dict] = {}
    # Lowered like the ids deferred_carriers returns, so the goal never passes as its own carrier.
    own_id = str(goal.get("id") or "").lower()

    def needs_fix(n: int, status: Optional[str] = None, carrier: bool = False) -> None:
        f = fix.setdefault(n, {"n": n, "status": None, "needs_carrier": False})
        f["status"] = status or f["status"]
        f["needs_carrier"] = f["needs_carrier"] or carrier

    if not parsed["rows"] and not parsed["malformed"]:
        problems.append(f"the note has no evidence table: {len(outcomes)} outcome(s) need "
                        f"one OUTCOME row each")
        for i in range(1, len(outcomes) + 1):
            needs_fix(i)
    for m in parsed["malformed"]:
        problems.append(f"OUTCOME {m['n']}: the status after the colon must be MET or "
                        f"NOT MET (got: {m['header'][:80]!r})")
        needs_fix(m["n"])

    by_n: Dict[int, List[dict]] = {}
    for r in parsed["rows"]:
        by_n.setdefault(r["n"], []).append(r)
    malformed_n = {m["n"] for m in parsed["malformed"]}
    for i, text in enumerate(outcomes, start=1):
        rows = by_n.get(i, [])
        if not rows:
            if parsed["rows"] and i not in malformed_n:
                problems.append(f"OUTCOME {i} has no row (\"{text[:70]}\")")
                needs_fix(i)
            continue
        if len(rows) > 1:
            problems.append(f"OUTCOME {i} has {len(rows)} rows. Write one")
            needs_fix(i, rows[-1]["status"])
            continue
        row = rows[0]
        row_problems: List[str] = []
        needs_carrier = False
        body = row["text"]
        if row["status"] == "NOT MET":
            c_problem, c_warns = _check_not_met(body, own_id, carrier_status)
            if c_problem:
                row_problems.append(c_problem)
                needs_carrier = True
            warnings += [f"OUTCOME {i}: {w}" for w in c_warns]
        else:
            # : the concrete-token test counts only what the row ADDS to
            # its outcome — a restatement carrying the outcome's own figures states a
            # verdict, not a value. An explicit "Source:" citation keeps the row
            # passing even when its figure also appears in the outcome (the DO).
            if not EVIDENCE_RE.search(_strip_outcome_text(body, text)) \
                    and not SOURCE_MARKER_RE.search(body):
                row_problems.append("MET with no measured value. Cite the value and its "
                                    "source (an output excerpt, a path, a sha, timestamps)")
            p_probs, p_warns = _check_paths(body, roots, probe, cache)
            row_problems += p_probs
            warnings += [f"OUTCOME {i}: {w}" for w in p_warns]
            warnings += [f"OUTCOME {i}: {w}" for w in _check_quoted_values(body, roots, probe, cache)]
            #  advisory: a MET row whose closing note says the outcome is
            # NOT MET / NOT DONE / NOT PROVEN elsewhere is an `internal` contradiction
            # the audit measured (8 of 80). Surface it; never refuse (FP 23.2% > catch).
            neg_cues = [m.group(0) for m in NEG_CUE_RE.finditer(note)]
            if neg_cues:
                warnings.append(
                    f"OUTCOME {i}: the closing note also says {neg_cues[0]!r} elsewhere — "
                    f"if that refers to THIS outcome the row and the note disagree (the "
                    f"audit's `internal` kind). Split the outcome into its clauses and "
                    f"confirm each is met (rb-13318); an honest partial sub-clause is fine.")
            bound = TIME_BOUND_RE.search(text)
            approx = APPROX_INTERVAL_RE.search(body)
            if bound or approx:
                ts = timestamps(body)
                if len(ts) < 2:
                    why = (f"outcome {i} sets a time bound ({bound.group(0).strip()!r})" if bound
                           else f"the row states an approximate interval ({approx.group(0).strip()!r})")
                    row_problems.append(
                        f"{why}, and the row cites {len(ts)} timestamp(s). Cite the two "
                        f"timestamps the interval was measured between (e.g. POST 08:50:29 -> "
                        f"first seen 08:52:24)")
        problems += [f"OUTCOME {i} ({row['status']}): {p}" for p in row_problems]
        rows_out.append({"n": i, "status": row["status"], "problems": row_problems,
                         "needs_carrier": needs_carrier})
        if row_problems:
            needs_fix(i, row["status"], needs_carrier)
    extra = sorted(n for n in by_n if n > len(outcomes) or n < 1)
    if extra:
        warnings.append(f"row(s) {extra} match no outcome ({len(outcomes)} in {field})")
        # A NOT MET row names a gap whichever outcome it numbers, and a completed close must give
        # that gap an owner (). Past an agent leg the rows describe the user leg, which
        # waits on a person rather than a goal.
        if field == "outcomes":
            for n in extra:
                for row in by_n[n]:
                    if row["status"] != "NOT MET":
                        continue
                    c_problem, c_warns = _check_not_met(row["text"], own_id, carrier_status)
                    if c_problem:
                        problems.append(f"OUTCOME {n} (NOT MET, matches none of the "
                                        f"{len(outcomes)} declared outcome(s)): {c_problem}")
                        needs_fix(n, "NOT MET", True)
                    warnings += [f"OUTCOME {n}: {w}" for w in c_warns]

    return {"decision": "block" if problems else "pass", "field": field,
            "required": len(outcomes), "rows": rows_out,
            "fix": [fix[n] for n in sorted(fix)],
            "problems": problems, "warnings": warnings}


FORMAT_HELP = (
    "  Format: one row per outcome, and a blank line ends a row.\n"
    "    OUTCOME <n>: MET - <measured value>. Source: <command + output excerpt | path |"
    " store key | sha | the two timestamps>\n"
    "    OUTCOME <n>: NOT MET - <what is missing>; deferred to <goal-id>\n")


#: The slot a Residual carrier's description gets for its parent's design cautions (): a carrier that
#: carries only the WHAT drops the HOW-NOT, and the next Body designs the fix the parent already rejected.
CAUTIONS_LABEL = "DESIGN CAUTIONS carried from"

#: goal-field-append's marker is its idempotency key, so each fix takes a new one.
FIX_MARKER = "closure-fix-"
_FIX_SENTINEL_RE = re.compile(r"^\[appended:" + re.escape(FIX_MARKER) + r"(\d+)\]", re.MULTILINE)

#: The two rows remedy_lines() prints for the closer to fill in. Their angle-bracket parts are BLANKS, and
#: goal-field-append refuses an outcome_note row that still holds one (: on 2026-11-20 a worker Body
#: appended them unfilled as closure-fix-1 to closure-fix-56 between 17:37Z and 18:00Z; every close was refused
#: again, and each refusal offered the next marker).
NOT_MET_ROW_BLANK = "NOT MET - <what is missing>; deferred to <live goal-id>"
MET_ROW_BLANK = "MET - <measured value>. Source: <command + output | path | sha>"
TEMPLATE_BLANKS = tuple(re.findall(r"<[^<>\n]+>", NOT_MET_ROW_BLANK + " " + MET_ROW_BLANK))


def template_blank_rows(text: str) -> List[Tuple[int, str]]:
    """(outcome n, blank) for each outcome row of `text` that still holds one of TEMPLATE_BLANKS. Rows are
    read as the gate reads them (parse_rows): a row a later "(corrected)" row supersedes does not count, and
    a blank quoted in prose outside any row is text."""
    out: List[Tuple[int, str]] = []
    for row in parse_rows(text)["rows"]:
        body = row["header"] + "\n" + row["text"]
        hit = next((b for b in TEMPLATE_BLANKS if b in body), None)
        if hit:
            out.append((row["n"], hit))
    return out


def worker_release_lines(goal_id: str, result: dict, source: str = "world") -> List[str]:
    """The release that leads a WORKER Body's remedy when an outcome row reads NOT MET.

    A NOT MET row is this goal's own outcome, unmet: the pass did not finish the goal. worker-loop
    Phase 4a names the honest status for that (DID NOT FINISH: release), and open_claim_text leads
    with the same command for the same reason (guard-6805). The carrier filing below offered a
    worker the other road: file a "Residual:" goal for its own remainder and close completed. Measured
    2026-12-01 over worker closes of one-off goals since 11-27, split by the harness that closed them:
    8 of 27 closes on the 131k-window harness and 12 of 274 on the other deferred an unmet outcome to
    a goal filed FROM the goal being closed (origin residual: or decomposition:<goal>), and 13 of the
    first harness's 15 such carriers were titled "Residual:". Five of the six closes a blind review
    failed over 11-28..12-01, read against each goal's own outcomes, had closed with an outcome NOT MET
    and deferred. So for a worker the release leads and the filing is not offered; a row may still
    defer to another live goal whose own work the gap is."""
    ns = [str(f["n"]) for f in result.get("fix") or [] if f.get("status") == "NOT MET"]
    if not ns:
        return []
    return [f"  Outcome {', '.join(ns)} reads NOT MET, so this pass did not finish {goal_id}. A worker Body "
            "releases unfinished work instead of closing it (worker-loop Phase 4a, DID NOT FINISH): the goal "
            "stays open with your summary, and the next pass resumes it. Run this instead of the close:",
            f"bash core/scripts/iteration-close.sh --phase verify --goal {goal_id} --status released "
            f"--source {source} --outcome <deep|routine> --summary \"<what this pass did and what is left>\"",
            "  Close it only when each NOT MET gap is ANOTHER live goal's own work: name that goal in the row."]


def remedy_lines(goal_id: str, result: dict, *, goal: Optional[dict] = None, note: str = "",
                 stored: bool = False, source: str = "world", worker: bool = False) -> List[str]:
    """The commands that fix a refused close, filled in for this goal ().

    Measured 2026-10-08 on a fleet box: after one refusal a worker Body read framework
    source 14 times and took four tries over 85 minutes to file a carrier, and
    3.5 h later still had a 3,021-character note to rebuild by hand. So the
    refusal hands over both commands:
      - when a NOT MET row names no open goal, the filing that makes one, after the
        two answers that need none: finish it, or cite the goal that has it. Its
        origin is residual:<goal>, which the residual-work gate's own-provenance
        path reads (rb-102237: it was decomposition:<goal>, which read every
        carrier as an HTN child). It parks, and a parked goal holds the rest; what
        is left of the owner's ask commits by that origin (gates.intake_route). Its
        priority is never the finished goal's: that copy made 69 of 134 leftovers
        HIGH in the 72 h to 2026-12-26;
      - when the note is the record's stored one, an append of one row per
        failing outcome. Nothing else in the note changes, so there is nothing to
        rebuild and no shrink for the daemon to refuse.
    A worker Body (worker=True) is handed the release instead of the filing:
    worker_release_lines says why, with the measurement.
    Commands sit at column 0, where a here-document needs its closing word."""
    goal = goal or {}
    fix = result.get("fix") or []
    lines: List[str] = worker_release_lines(goal_id, result, source) if worker else []
    released = bool(lines)
    parsed_note = parse_rows(note)
    if fix and not parsed_note["rows"] and not parsed_note["malformed"]:
        # No table at all: the problem names only a count, so the closer had to fetch the goal to learn what
        # each row answers. Measured 2026-11-29 over 24 h of worker-Body closes: 6 of 8 refusals of this gate
        # () had no table, and the Bodies read gate source next instead of writing the rows.
        outcomes, _field = required_outcomes(goal, note)
        if outcomes:
            lines.append(f"  The {len(outcomes)} outcome(s) to answer, one row each, in this order:")
            lines += [f"    {i}. {' '.join(t.split())[:110]}" for i, t in enumerate(outcomes[:8], start=1)]
            if len(outcomes) > 8:
                lines.append(f"    ... and {len(outcomes) - 8} more: aspirations-query.sh --goal-field id {goal_id} --full")
    if any(f.get("needs_carrier") for f in fix) and not released:
        m = re.match(r"^g-(\d+)-", goal_id)
        body = {"title": "Residual: <what is missing>",
                "priority": "MEDIUM", "participants": ["agent"],
                "category": goal.get("category") or "<category>",
                "origin_signal": f"residual:{goal_id}",
                "verification": {"outcomes": [f"<each outcome of {goal_id} it still has to meet>"]},
                "description": (f"<what is missing>, left open by {goal_id}. Read {goal_id} progress_note "
                                f"and outcome_note before designing. {CAUTIONS_LABEL} {goal_id}: <copy each "
                                f"caution, do-not or carry-forward line, or write none found after reading "
                                f"both>.")}
        lines += ["  Finish it here if you can. An open goal holds it? Put its id in the row (not a parked one "
                  "for the owner's ask). Neither? File it and put its id there. It parks and holds the rest; "
                  "for the owner's ask it commits:",
                  f"bash core/scripts/aspirations-add-goal.sh --source {source} "
                  f"{'asp-' + m.group(1) if m else '<asp-id>'} <<'GOAL'",
                  json.dumps(body), "GOAL"]
    if stored and fix:
        parsed = parse_rows(note)
        had = {e["n"] for k in ("rows", "malformed", "superseded") for e in parsed[k]}
        k = 1 + max((int(x) for x in _FIX_SENTINEL_RE.findall(note or "")), default=0)
        lines += ["  Fix the stored note in place: this appends a row per failing outcome, and a "
                  "(corrected) row replaces the earlier rows for its outcome:",
                  f"bash core/scripts/goal-field-append.sh --source {source} {goal_id} "
                  f"outcome_note {FIX_MARKER}{k} --value-stdin <<'ROWS'"]
        for f in fix[:8]:
            head = f"OUTCOME {f['n']}" + (" (corrected)" if f["n"] in had else "")
            lines.append(f"{head}: {NOT_MET_ROW_BLANK}" if f.get("status") == "NOT MET" else
                         f"{head}: {MET_ROW_BLANK}")
        lines.append("ROWS")
        if len(fix) > 8:
            lines.append(f"  Add outcome(s) {', '.join(str(f['n']) for f in fix[8:])} the same way.")
    return lines


def refusal_text(goal_id: str, result: dict, note_source: str,
                 remedy: Optional[List[str]] = None, stored: bool = False) -> str:
    """Short on purpose: a lesser model acts on the first screen of a refusal
    (the g-375-10 lesson). Names each failing row, the note that was read, the
    fix, and the one retry. The fix is remedy_lines(): for a stored note its
    append rows stand in for the format, unless an outcome's status is not
    known yet (no table, a missing row, a malformed one), when the rows show
    only the MET form and the closer still needs both."""
    lines = [f"closure-evidence-gate: REFUSED. {goal_id} status was NOT changed: the closure "
             f"note must show a measured value for each verification outcome (g-375-05)."]
    probs = result.get("problems") or []
    lines += [f"  - {p}" for p in probs[:8]]
    if len(probs) > 8:
        lines.append(f"  - ... and {len(probs) - 8} more")
    lines.append(f"  Note checked: {note_source}.")
    appends = bool(stored and remedy)
    if not appends or any(f.get("status") is None for f in result.get("fix") or []):
        lines.append(FORMAT_HELP.rstrip("\n"))
    lines += remedy or []
    # The file REPLACES the note, and the daemon refuses a replacement under 25% of
    # a note over 2000 chars (field_shrink.py) with an override iteration-close
    # does not forward. Rows ABOVE the current text never shrink it (guard-1532).
    rerun = ("Then re-run this same close as it was. Or rewrite the whole note: re-run it"
             if appends else "Then re-run this same close")
    lines.append(f"  {rerun} with --outcome-note-file <file>. The file REPLACES "
                 f"the record's note: put the rows first and keep the note's current text below "
                 f"them (read it: bash core/scripts/aspirations-query.sh --goal-field id {goal_id} "
                 f"--full). For a false refusal, add --override-closure-evidence \"<why>\" (audited).")
    return "\n".join(lines)


# ─── the session-scratch advisory () ──────────────────────────────
#
# A per-session dir (agents/<agent>/sessions/<SID>/) never syncs: its dirname is
# in owncloud_sync._EXCLUDE_DIRS. Nor does the one session-scratch home that
# replaced its scratch/ on 2026-11-09, agents/<agent>/temp/scratch/<SID>/
# (owncloud_sync._is_machine_local). So a note that cites a suite log, probe output
# or census file in either cites evidence that only the closing box can open. A
# reviewer on any other box has to re-derive the claim or record it unverified.
# Measured 2026-09-27: 14 of the first 39 close reviews flagged it, and
# guard-7485 is the behavioural rule: keep the path as a pointer, inline the
# lines it rests on, and name the host.
#
# This half is ADVISORY. It never refuses, because a closure can be sound and
# still cite a pointer; the cost of the gap falls on the reviewer, not the close.

# An excerpt is a backticked or quoted span of 12+ characters with a space in
# it: an output line, or a command. A lone name or a lone path has no space.
EXCERPT_RE = re.compile(r"`([^`\n]+)`|\"([^\"\n]+)\"|\u201c([^\u201d\n]+)\u201d")
# A host is named as "hostname <box>", "hostname: <box>" or "host=<box>". The
# CLI also passes this box's own hostname, which counts anywhere in the note.
# Not after a dash, so a command's --host=127.0.0.1 flag names no host.
HOST_RE = re.compile(r"(?<![\w-])hostname\b[ \t]*[:=]?[ \t]*[`\"(]?[A-Za-z0-9][\w.-]*"
                     r"|(?<![\w-])host[ \t]*[:=][ \t]*[`\"(]?[A-Za-z0-9][\w.-]*", re.IGNORECASE)
# \r too: a note written on Windows (or a CRLF summary on stdin) has "\r\n\r\n"
# between paragraphs, and without it the whole note reads as one paragraph.
PARAGRAPH_RE = re.compile(r"\n[ \t\r]*\n")


def session_path_re(sessions_dirname: str) -> "re.Pattern[str]":
    """A path that runs through <sessions_dirname>/<SID>/, or through the one
    session-scratch home temp/scratch/<SID>/, into something below it. The SID
    must be hex, 8+ characters with dashes allowed, so a product repo's
    src/sessions/handlers/ does not match. path_tokens() has already dropped
    placeholders such as <SID>, so a note describing the convention does not
    match either."""
    return re.compile(r"(?:^|[\\/])(?:" + re.escape(sessions_dirname)
                      + r"|temp[\\/]scratch)[\\/][0-9A-Fa-f]{8}[0-9A-Fa-f-]*[\\/][^\\/]")


def has_excerpt(text: str) -> bool:
    for m in EXCERPT_RE.finditer(text):
        span = next(g for g in m.groups() if g is not None).strip()
        if len(span) >= 12 and " " in span:
            return True
    return False


def names_host(note: str, hostname: str = "") -> bool:
    if HOST_RE.search(note):
        return True
    return bool(hostname) and re.search(
        r"(?<![\w.-])" + re.escape(hostname) + r"(?![\w-])", note, re.IGNORECASE) is not None


def scratch_citations(note: str, *, sessions_dirname: str, hostname: str = "") -> List[dict]:
    """One entry per paragraph (blank-line separated, 1-based) that cites a
    per-session path and is missing what a reviewer on another box needs:
    {"paragraph": n, "paths": [...], "missing": ["excerpt", "host"]}. The
    excerpt must sit in the same paragraph as the path it backs; the host may
    be named anywhere in the note. [] means nothing to advise."""
    sess = session_path_re(sessions_dirname)
    note = note or ""
    hosted = names_host(note, hostname)
    out: List[dict] = []
    for n, para in enumerate(PARAGRAPH_RE.split(note), start=1):
        paths = [t for t in path_tokens(para) if sess.search(t)]
        if not paths:
            continue
        missing = ([] if has_excerpt(para) else ["excerpt"]) + ([] if hosted else ["host"])
        if missing:
            out.append({"paragraph": n, "paths": paths, "missing": missing})
    return out


def advisory_text(goal_id: str, found: List[dict], hostname: str = "") -> str:
    """Short, like the refusal: where it fired, what is missing, the fix."""
    lines = [f"closure-evidence-gate: ADVISORY (g-375-52, never refuses). {goal_id}'s note cites "
             f"session-scratch evidence that no other box can open:"]
    for f in found[:6]:
        state = "no lines inline beside it" if "excerpt" in f["missing"] else "lines inline"
        lines.append(f"  - paragraph {f['paragraph']}: {', '.join(f['paths'][:2])} ({state})")
    if len(found) > 6:
        lines.append(f"  - ... and {len(found) - 6} more")
    if any("host" in f["missing"] for f in found):
        lines.append("  The note names no host.")
    lines.append(f"  Keep each path as a pointer. Beside it, quote in backticks the lines the claim "
                 f"rests on: the VERDICT or TOTAL line with its command, a count with its predicate, "
                 f"or the decisive probe output. Name the box as \"hostname {hostname or '<box>'}\" "
                 f"(guard-7485).")
    return "\n".join(lines)
