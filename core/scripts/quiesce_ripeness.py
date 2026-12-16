"""Quiesce-window ripeness evaluator — pure parse + verdict, behind a thin I/O edge (main).

WHAT THIS OWNS. `world/conventions/fleet-quiesce-window.md` states that ripeness
"is evaluated on a recurring cadence so the SYSTEM surfaces 'the window is ripe'
rather than the user having to ask", and names a host sub-check. Until g-353-26
that wiring did not exist anywhere -- and the convention's own design ("the check
emits NOTHING when the verdict is hold") made a NEVER-WIRED evaluator and a
STANDING HOLD produce byte-identical output: silence plus a stale verdict line.
That is the guard-1419 shape -- one silence, two explanations, opposite actions
(keep waiting vs. call the window). This module is the disambiguator, so it is
deliberately LOUD about which of the two it is reporting.

THE STALE-ROW PROBLEM, which is the whole reason this is not a sum over YES rows.
A manifest row's "Window-ready?" cell is written by its AUTHOR at admission time
and is not updated when the item later runs. Measured 2026-08-13: five rows
(Q1/Q2/Q5/Q6/Q7) still read YES while the file's own outcome record above them
showed all five executed in the 2026-08-10 window. Summing the YES cells counts
finished work and manufactures ripeness -- the exact failure that would spend a
window (five terminals on five boxes) on an empty batch. So every row carrying a
goal id is cross-checked against that goal's LIVE status, and a row whose goal is
terminal is reported as `stale_row` rather than counted. A ready row that names
no goal, or a goal that resolves to nothing, cannot be cross-checked at all, so
it is reported as `unverifiable` rather than counted (g-115-7268).

WHY THE CROSS-CHECK IS A REPORT AND NOT A SILENT FILTER. The convention's own
rb-5301 lesson says goal status LAGS live state and every row must be re-probed
against live state before a window is spent. So goal status is the cheapest
machine-readable signal, NOT ground truth: it can be stale in BOTH directions. A
row silently dropped for a terminal goal would hide exactly the disagreement a
human needs to see, so the drop is always named in the payload.

The verdict functions are pure: no file reads, no network, no writes. The caller
supplies the markdown text and a goal-status map; they return a verdict dict. That
split is what lets the whole ladder be unit-tested without a world. The I/O edge
(main, at the bottom) gathers those inputs and writes the stamp; it takes its
goal-store query as a parameter, so a test drives it the same way (g-115-15761).
"""
from __future__ import annotations

import datetime
import json
import os
import re
import subprocess
import sys
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

# : the goal-id grammar has ONE source (goal_id_patterns.py). This
# module is stdlib-only, so it sets its own sys.path entry the same way
# goal-resolve.py does, rather than importing _paths.
if os.path.dirname(os.path.abspath(__file__)) not in sys.path:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from goal_id_patterns import (  # noqa: E402  
    GOAL_ID_BODY_WIDE as _GOAL_ID_BODY,
    GOAL_ID_IN_TEXT_WIDE as _GOAL_ID_RE,
)

# Terminal goal statuses — a row pointing at one of these has already run. This is
# the engine's own set (aspirations.TERMINAL_GOAL_STATUSES), kept as a LITERAL
# because this module is stdlib-only; tests/test_quiesce_ripeness.py pins the copy.
# It held three of the five once: a row naming a goal that was decomposed into
# children, or superseded by another, counted as ready work ().
TERMINAL = frozenset({"completed", "skipped", "expired", "decomposed", "superseded"})

# Criterion (a) floor, from the convention: "the window-READY items total >= 30
# min of work. Below 30 min the ceremony costs more than the work."
BATCH_FLOOR_MINUTES = 30

# The defer marker the convention NAMES as the criterion-(b) trigger. Kept for
# reference only -- do NOT match on it. Measured 2026-08-13: the sole goal in the
# fleet actually frozen on this window (, manifest row Q1) carries
# `human_blocked: requires a fleet-quiesced window only the user can create ...`,
# so an exact-prefix match finds zero and reports a healthy hold forever. The
# caller matches SUBSTRINGS over defer_reason instead -- see
# QUIESCE_DEFER_TOKENS / is_quiesce_frozen_defer below, which own that predicate
# now (the caller used to inline it, and the two drifted). The reason string
# names what was MATCHED rather than this nominal form --
# a verdict that cites a marker the evidence does not contain is the kind of
# authoritative-sounding wrongness that survives review.
QUIESCE_DEFER_MARKER_NOMINAL = "precondition_unmet:fleet_quiesced_window"

# The substrings the criterion-(b) scan actually matches, lowercased. Widened
# 2026-09-05 () from the bare "quiesce" the caller used to inline.
#
# WHY: the master quiet-window goal mandates a registration prefix of the form
# `human_blocked: quiet-window member of <master-goal-id> —`, and that phrase
# contains "quiet-window", NOT "quiesce". So the detector was keyed on a word
# the registration convention does not require, and membership was decided by
# incidental prose. The built-in positive control: two goals carrying the
# IDENTICAL registered prefix landed on opposite sides of the old predicate —
# one matched only because its narrative happened to say "quiesced-fleet-window"
# later on. Measured over 2,432 non-terminal goals: old predicate 2 hits, this
# one 5. The three it had been missing were a HIGH member whose own defer read
# `WINDOW-READY: YES`, a MEDIUM member, and a HIGH goal whose defer says
# verbatim "Clears when <master>'s quiet window lifts".
#
# This is `reclaim-routed-work.md` rule 7: a reclaim predicate must not be
# NARROWER than the gate that creates the population, or the gate's correct
# operation fills the blind spot and the sweep reports clean forever. The
# missing HIGH member was invisible to BOTH criteria at once, because the
# manifest row for it says (correctly) "must NOT also be counted here as ready
# minutes, it reaches ripeness via criterion (b)" — an anti-double-count rule
# that is right on its own and, paired with this narrow predicate, produced a
# total blind spot.
#
# THE SPACED FORM "quiet window" IS DELIBERATELY EXCLUDED, and the exclusion is
# measured rather than cautious. That phrase has a SECOND, unrelated sense in
# this fleet: a HEAD-quiet window (no git merges for N minutes, so a long test
# run is not voided mid-flight). A live goal uses it that way — "a >=187 min
# quiet window opens here" — and admitting it would report a goal as
# fleet-quiesce-frozen that its author never registered. The hyphenated form is
# the registration vocabulary; the spaced form is the collision.
QUIESCE_DEFER_TOKENS = ("quiesce", "quiet-window")


def is_quiesce_frozen_defer(defer_reason: Optional[str]) -> bool:
    """True when a goal's defer_reason registers it as waiting on a quiesced fleet.

    Single source of truth for criterion (b). The defer scan (gather_goal_state)
    calls THIS; nothing may re-inline a substring test, or the two drift the next time the
    registration vocabulary moves (which is exactly how the 2026-09-05 gap
    opened: the vocabulary moved on 2026-08-23 and the inline test did not).
    """
    return any(t in (defer_reason or "").lower() for t in QUIESCE_DEFER_TOKENS)


# One goal-id grammar for both readers of the convention -- the manifest's goal
# cells and the master marker below -- so the two cannot drift apart (rb-13175).
# : BOTH halves now come from goal_id_patterns.py (the single source).
# _GOAL_ID_BODY is the wide-asp body fragment (1-4 digit asp -- this site's
# pre-conversion acceptance set, unchanged); _GOAL_ID_RE is the word-boundary
# scan composed from it. The master marker below still composes on the BODY
# fragment for its capture group.
# The first cell of a manifest row: Q<N>, however an author decorated it (bold,
# code, italics) and with a suffix for a split item (Q5a). A row whose id was bold
# or suffixed used to be dropped without a word, and a dropped READY row is
# invisible: there is nothing to count and nothing to warn about ().
_Q_ID_RE = re.compile(r"^[*\x60_\s]*(Q\d+[A-Za-z0-9.\-]*)[*\x60_\s]*$")
# Ranges use an EN DASH in this file ("~70–90 min"), not a hyphen. Matching only
# ASCII '-' silently reads "70–90" as the single number 70 with trailing junk;
# it happens to land on the conservative value here, so it would never announce
# itself. Both separators are accepted so the low-end rule is deliberate.
_MINUTES_RE = re.compile(r"(\d+)\s*(?:[-–—]\s*(\d+)\s*)?m", re.IGNORECASE)

# Readiness words match as WHOLE words (). As substrings, 'fresh-eyes'
# and 'NO (eyes on it)' read as YES, and 'UNDONE' read as DONE. The boundary is an
# explicit non-alphanumeric class, not \b, so '_' separates a word too
# (guard-1679). TOMBSTONE keeps its plural and past forms, which the substring
# match accepted and the convention's own prose uses (a narrowed predicate must
# keep every true positive, guard-4315). ABANDONED
# counts as done ON PURPOSE: abandoned work is not work to spend a window on, and
# a false ready is the costly error.
_READY_WORD_RE = re.compile(r"(?<![A-Z0-9])YES(?![A-Z0-9])")
_DONE_WORD_RE = re.compile(r"(?<![A-Z0-9])(?:DONE|TOMBSTONE[DS]?|ABANDONED)(?![A-Z0-9])")

# Struck-through text is retracted text: a cell that strikes out YES or DONE does
# not claim it. GFM ~~x~~, and the HTML forms an author may use instead.
_STRUCK_RE = re.compile(r"~~.*?~~|<(del|s|strike)\b[^>]*>.*?</\1\s*>", re.IGNORECASE | re.DOTALL)


def _live_text(cell: str) -> str:
    """The cell upper-cased, with its struck-through spans removed."""
    return _STRUCK_RE.sub(" ", cell).upper()


def _cell_says_done(cell: str) -> bool:
    """True when the readiness cell is a tombstone rather than a readiness claim.

    Checked BEFORE the YES test on purpose: a tombstone cell can contain both
    tokens ("DONE ... do not re-run" alongside a stale bold YES elsewhere in the
    row), and reading it as ready would re-admit finished work.
    """
    return bool(_DONE_WORD_RE.search(_live_text(cell)))


# A cell whose HEAD says NO is not ready, whatever it says later. A not-ready
# cell naturally names the condition that would make it ready ("NO -- ... set
# YES once a target is chosen"), and the whole-word YES test read exactly that
# as ready: caught while writing a row on 2026-11-23, and a false ready is the
# costly error. The head is the first WORD of the cell: whatever precedes it that
# is not a letter is decoration, however an author dressed it (bold, code, an
# emoji, a dash, brackets, a date). A list of known decorations was the first
# version of this and it missed an hourglass, a warning sign and N/A ().
# NOTE and NONE are not NO; N/A is.
_HEAD_NO_RE = re.compile(r"^[^A-Z]*(?:NOT?|N/A)(?![A-Z0-9])")


def _cell_says_ready(cell: str) -> bool:
    up = _live_text(cell)
    return not _HEAD_NO_RE.match(up) and bool(_READY_WORD_RE.search(up))


def parse_minutes(cell: str) -> Optional[int]:
    """Low end of an estimate cell, in minutes. None when unscoreable.

    Takes the LOW end of a range ("~20–30 min" -> 20) because criterion (a) is a
    floor: crossing it on the optimistic end of an estimate is how a half-batch
    gets a window called. Under-counting delays a window; over-counting spends
    one. Those costs are not symmetric.

    A row with no parseable estimate returns None and is reported as
    `unscoreable` -- never silently treated as 0, which would let an unestimated
    row sit in the ready set contributing nothing while looking counted. The
    convention's intake template calls Est. required for exactly this reason.
    """
    m = _MINUTES_RE.search(cell)
    if not m:
        return None
    return int(m.group(1))


def _split_cells(rest: str) -> List[str]:
    """Split a table row on its UNESCAPED pipes, the way GFM does.

    A backslash escapes the character after it, so `\\|` is a pipe inside a cell
    and `\\\\|` is a backslash followed by a delimiter. Splitting on every raw
    pipe instead shifted every later column by one per escaped pipe, and the
    shifted readiness cell was then read out of the estimate column: measured on
    the live manifest 2026-09-29, one row whose readiness cell says YES was read
    as not-ready, and one tombstone as merely not-ready (g-115-7268, g-115-11307).
    Cell text is returned unmodified, escapes included.
    """
    cells: List[str] = []
    buf: List[str] = []
    i = 0
    while i < len(rest):
        ch = rest[i]
        if ch == "\\" and i + 1 < len(rest):
            buf.append(rest[i:i + 2])
            i += 2
            continue
        if ch == "|":
            cells.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    cells.append("".join(buf))
    return cells


# The manifest's columns by HEADER NAME, each matched on a normalised prefix: the
# live header says "Owner" where a fixture says "Who", and "Why quiesce is REQUIRED
# (evidence)" where another says "Why". Position is not a contract: a positional
# read (cells[4] is the estimate) shifted silently whenever a column was inserted
# mid-table, with no error and no failing test (guard-3457). Underscores are NOT
# stripped from the names as emphasis (review_by would become reviewby).
_COLUMNS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("item", ("item",)),
    ("why", ("why",)),
    ("shape", ("shape",)),
    ("who", ("who", "owner")),
    ("est", ("est",)),
    ("ready", ("window-ready", "window ready")),
)


def _header_name(cell: str) -> str:
    return re.sub(r"[*\x60]", "", cell).strip().lower()


def _split_row(line: str) -> Optional[Tuple[str, List[str]]]:
    """(first cell, the cells after it) of a table line, or None for any other line."""
    s = line.strip()
    if not s.startswith("|"):
        return None
    cells = [c.strip() for c in _split_cells(s[1:])]
    if len(cells) > 1 and not cells[-1]:
        cells.pop()  # the closing pipe
    return cells[0], cells[1:]


def _read_table(block: List[str], first_line: int, rows: List[Dict[str, Any]],
                problems: List[str]) -> None:
    """Add the manifest rows of one table to rows, or say why it cannot be read."""
    qrows: List[Tuple[str, List[str]]] = []
    for line in block:
        parts = _split_row(line)
        m = _Q_ID_RE.match(parts[0]) if parts else None
        if m and len(parts[1]) >= 6:
            qrows.append((m.group(1), parts[1]))
    if not qrows:
        return  # no row of the manifest's width: an outcome table, or not a table of ours
    head = _split_row(block[0])
    names = [_header_name(c) for c in head[1]] if head else []
    col: Dict[str, int] = {}
    for field, prefixes in _COLUMNS:
        for idx, name in enumerate(names):
            if name.startswith(prefixes):
                col[field] = idx
                break
    missing = [prefixes[0] for field, prefixes in _COLUMNS if field not in col]
    if missing:
        problems.append(
            f"the manifest table at line {first_line} has no column named "
            f"{', '.join(missing)} (header: {' | '.join(names)})")
        return
    width = max(col.values()) + 1
    for qid, cells in qrows:
        if len(cells) < width:
            problems.append(
                f"{qid} has {len(cells)} cells, the header at line {first_line} needs {width}")
            continue
        item, shape, who = cells[col["item"]], cells[col["shape"]], cells[col["who"]]
        est, ready = cells[col["est"]], cells[col["ready"]]
        goal_ids = _GOAL_ID_RE.findall(item)
        rows.append({
            "qid": qid,
            "item": item[:300],
            "goal_id": goal_ids[0] if goal_ids else None,
            "shape": shape[:40],
            "who": who[:60],
            "est_raw": est[:80],
            "est_minutes": parse_minutes(est),
            "ready_raw": ready[:300],
            "done": _cell_says_done(ready),
            "ready_claimed": _cell_says_ready(ready) and not _cell_says_done(ready),
        })


def parse_manifest(markdown: str) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Manifest rows, and the reasons any manifest-shaped table could not be read.

    A table is the manifest when it holds a row keyed Q<N> of the manifest's width
    (six cells after the id). The outcome tables are keyed by the SAME Q-ids but are
    two columns wide, which is what separates them -- not their place in the file,
    which moves every time a window is held. Columns are then found by header name
    (see _COLUMNS), split on unescaped pipes only (see _split_cells). A header that
    does not name every column, or a row too narrow for its header, is a PROBLEM and
    never a guess: evaluate() refuses to score, because a positional guess reads the
    wrong cell as the readiness claim without a word (g-115-15761).
    """
    rows: List[Dict[str, Any]] = []
    problems: List[str] = []
    lines = markdown.splitlines()
    i = 0
    while i < len(lines):
        if not lines[i].lstrip().startswith("|"):
            i += 1
            continue
        j = i
        while j < len(lines) and lines[j].lstrip().startswith("|"):
            j += 1
        _read_table(lines[i:j], i + 1, rows, problems)
        i = j
    return rows, problems


def parse_rows(markdown: str) -> List[Dict[str, Any]]:
    """The manifest rows alone; parse_manifest also says what it could not read."""
    return parse_manifest(markdown)[0]


# The ONE machine-read line naming the CURRENT master quiet-window goal, at the
# start of a line: `<!-- quiet-window-master: <goal-id> -->`. Two readers share
# it: `evaluate` below, and the domain script that files new window members under
# the master. Prose that keeps the history of masters is not a "current" value:
# that script's first version matched the registration sentence, took the first
# of two, and filed a member under a superseded master (2026-11-23).
# ANCHORED AT LINE START on purpose (guard-6989): a document that explains the
# marker quotes it mid-line, and an unanchored match would turn documenting the
# marker into setting it.
_MASTER_MARKER_RE = re.compile(
    r"^<!--\s*quiet-window-master:\s*(" + _GOAL_ID_BODY + r")\s*-->", re.MULTILINE)


def parse_master_markers(markdown: str) -> List[str]:
    """Distinct goal ids named by master-marker lines, in file order.

    The caller owns the policy for anything but exactly one id. A reader that ACTS
    on the master must refuse: filing a member under the wrong goal is the failure
    the marker exists to prevent. `evaluate` excludes nothing and says so.
    """
    ids: List[str] = []
    for gid in _MASTER_MARKER_RE.findall(markdown):
        if gid not in ids:
            ids.append(gid)
    return ids


# Sentinel marking the ONE line this tool owns in the convention. A dedicated
# stamp rather than a rewrite of the hand-written "Current ripeness verdict"
# prose: the narrative verdict carries run order, caveats and reasoning a
# generator cannot reproduce, so a tool that overwrote it would destroy exactly
# the context a reader needs -- and the convention already refused the mirror of
# that mistake ("hand-stamping a verdict this file's own tooling is about to own
# would fork the instrument"). One owner per line, in both directions.
STAMP_SENTINEL = "<!-- ripeness-stamp -->"

# The stamp's SLOT is the first line that is the sentinel and nothing else, followed
# by a stamp line (or by nothing, at the end of the file). A document that explains
# the stamp quotes the sentinel mid-line, and a substring match took that prose for
# the slot and overwrote the line after it (; the master marker above is
# anchored at the line start for the same reason, guard-6989).
STAMP_LINE_PREFIX = "**Last evaluated"


def _stamp_slot(lines: List[str]) -> Optional[int]:
    """Index of the sentinel line of the stamp slot, or None when there is none."""
    for i, line in enumerate(lines):
        if line.strip() != STAMP_SENTINEL:
            continue
        if i + 1 >= len(lines) or lines[i + 1].startswith(STAMP_LINE_PREFIX):
            return i
    return None


def render_stamp(result: Dict[str, Any], now_iso: str, key: Optional[str] = None,
                 pending: Optional[str] = None) -> str:
    """One line recording that an evaluation HAPPENED, and what it said.

    Written on GO **and on HOLD**. The hold case is the load-bearing one and the
    entire reason this exists: the convention's no-chatter design makes a
    never-wired evaluator and a standing hold produce byte-identical silence, so
    without a dated line there is nothing to tell "evaluated, still holding" from
    "nobody is evaluating". A stamp that only appeared when ripe would reproduce
    the original defect exactly (guard-2352 -- a recorder placed only on the fire
    path is absent precisely on the population you need to account for).

    `key` (from `notify_decision`) rides at the end of the line as an HTML
    comment, invisible when the markdown renders, so the next run can tell a GO
    it already reported from a new one. `pending`, in a second comment, is a GO
    key reported but not yet acknowledged.
    """
    counts = result["counts"]
    tail = f" <!-- report-key: {key} -->" if key is not None else ""
    if pending is not None:
        tail += f" <!-- pending-report-key: {pending} -->"
    return (
        f"**Last evaluated: {now_iso} — {result['verdict']}** — {result['reason']}. "
        f"({counts['ready']} ready / {result['total_ready_minutes']} min, "
        f"{counts['stale_row']} stale-row, {counts['tombstoned']} tombstoned, "
        f"{counts['unverifiable']} unverifiable; "
        f"auto-written by `core/scripts/quiesce-ripeness-check.sh --update-verdict`.)"
        f"{tail}"
    )


# A GO IS REPORTED ONCE. The recurring sweep notifies the owner on every GO, so a
# standing GO -- members registered, the window date still pending -- re-sent the
# same report on every run, about 10.7 h apart (measured 2026-11-23, when two
# registered host-reboot members made the verdict GO for weeks ahead of the
# window). The stamp line now carries the CONTENT of the verdict, and a GO
# notifies only when that content changes: the verdict, the counted members, or
# the ready rows. Content, never a time window (rb-9388): a TTL cannot tell a
# report that was handled from one that merely waited long enough.
#
# A GO'S KEY COUNTS AS REPORTED ONLY ONCE THE SEND IS CONFIRMED (). The
# sweep notifies the owner AFTER the checker runs, so stamping the key in that run
# silenced a notification that failed or was lost: every later run said "already
# reported" and the owner was never told. A run that reports a GO holds its key as
# pending, and `--ack-report <key>`, run after the send is confirmed, stamps it.
REPORT_KEY_RE = re.compile(r"<!-- report-key: (.*?) -->")
PENDING_KEY_RE = re.compile(r"\s*<!-- pending-report-key: (.*?) -->")


def report_key(result: Dict[str, Any]) -> str:
    """Verdict, counted members and ready rows, each sorted and de-duplicated.

    Sorted because the defer scan lists goals in store order, which moves when a
    goal changes status: an order change is not news.
    """
    members = ",".join(sorted({g for g in result.get("quiesce_deferred_goals") or [] if g}))
    ready = ",".join(sorted({r.get("qid") or "" for r in result.get("ready") or []}))
    return f"{result['verdict']};members={members};ready={ready}"


def previous_report_key(markdown: str) -> Optional[str]:
    """The key in the stamp line, or None: no stamp slot, no line after it, or a
    stamp written before keys existed. None never equals a key, so the first GO
    after any of those notifies."""
    lines = markdown.splitlines()
    i = _stamp_slot(lines)
    if i is None or i + 1 >= len(lines):
        return None
    m = REPORT_KEY_RE.search(lines[i + 1])
    return m.group(1) if m else None


def pending_report_key(markdown: str) -> Optional[str]:
    """The key the stamp line holds as reported but not yet acknowledged, or None."""
    lines = markdown.splitlines()
    i = _stamp_slot(lines)
    if i is None or i + 1 >= len(lines):
        return None
    m = PENDING_KEY_RE.search(lines[i + 1])
    return m.group(1) if m else None


ACK_DONE = "acknowledged"
ACK_ALREADY = "already acknowledged"
ACK_NOT_PENDING = "not pending"


def apply_ack(markdown: str, key: str) -> Tuple[str, Optional[str]]:
    """Return (outcome, new text or None for no change). A pending key that matches
    becomes the report key, which is what stops the next run reporting that GO again.
    Any other key changes nothing."""
    if pending_report_key(markdown) != key:
        return (ACK_ALREADY if previous_report_key(markdown) == key else ACK_NOT_PENDING), None
    lines = markdown.splitlines(keepends=True)
    i = _stamp_slot(lines)
    body = lines[i + 1].rstrip("\r\n")
    end = lines[i + 1][len(body):]
    body = REPORT_KEY_RE.sub("", PENDING_KEY_RE.sub("", body)).rstrip()
    lines[i + 1] = f"{body} <!-- report-key: {key} -->{end}"
    return ACK_DONE, "".join(lines)


def notify_decision(
    result: Dict[str, Any], prev_key: Optional[str], degraded: bool = False
) -> Tuple[bool, Optional[str]]:
    """Return (notify, key to stamp).

    Only a GO notifies, and only when its key differs from the stamped one. The
    suppression sits BELOW the read-quality guards (guard-6943): a run that could
    not be trusted -- CANNOT-EVALUATE, or `degraded` (the caller's read of the goal
    store was incomplete: a scan or lookup failed, or the scan read no goals) --
    never suppresses a GO and never overwrites the stamped key, so a
    bad read can neither silence a report nor reset what the next sound run
    compares against.
    """
    is_go = result["verdict"] == "GO"
    if degraded or result["verdict"] == "CANNOT-EVALUATE":
        return is_go, prev_key
    key = report_key(result)
    return is_go and key != prev_key, key


def apply_stamp(markdown: str, stamp: str) -> Optional[str]:
    """Replace the line after the sentinel. None when there is no stamp slot.

    Returns None rather than inserting the sentinel: a tool that creates its own
    write target on a file it does not find as expected will happily stamp a
    renamed, moved, or half-migrated document. No slot is a condition for the
    caller to report, not to repair -- and that includes a sentinel whose next line
    is not a stamp, which means the document changed under the tool.
    """
    lines = markdown.splitlines(keepends=True)
    i = _stamp_slot(lines)
    if i is None:
        return None
    nl = "\n" if not stamp.endswith("\n") else ""
    if i + 1 < len(lines):
        lines[i + 1] = stamp + nl
    else:
        if not lines[i].endswith("\n"):
            lines[i] += "\n"  # else the stamp is glued to the sentinel and no slot is found next run
        lines.append(stamp + nl)
    return "".join(lines)


def _cannot_evaluate(n_rows: int, reason: str, counted: List[str],
                     master_info: Dict[str, Any], unregistered: List[str]) -> Dict[str, Any]:
    """The refusal payload: no verdict beats a plausible wrong one."""
    return {
        "verdict": "CANNOT-EVALUATE",
        "criterion_a": False,
        "criterion_b": False,
        "total_ready_minutes": 0,
        "batch_floor_minutes": BATCH_FLOOR_MINUTES,
        "reason": reason,
        "counts": {
            "rows_parsed": n_rows, "ready": 0, "stale_row": 0,
            "tombstoned": 0, "not_ready": 0, "unverifiable": 0,
            "unscoreable_estimate": 0,
        },
        "ready": [], "stale_row": [], "unverifiable": [], "unscoreable_estimate": [],
        "quiesce_deferred_goals": counted,
        "master": master_info,
        "unregistered_quiesce_mentions": unregistered,
    }


def evaluate(
    markdown: str,
    goal_status: Optional[Dict[str, Dict[str, Any]]] = None,
    quiesce_deferred: Optional[List[str]] = None,
    defer_text: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Score the manifest and return a ripeness verdict.

    `goal_status` maps goal-id -> {"status": str, "priority": str}. A ready
    row whose goal is absent from the map, or that names no goal at all, is NOT
    treated as terminal and is NOT counted as ready either: it is `unverifiable`,
    excluded from the ready minutes and named in the payload with its reason
    (g-115-7268). Such a row can never be caught as stale -- the failure this
    module exists for -- so counting it would let finished or never-filed work
    call a window. It is named rather than dropped, so a failed lookup never
    reads as a real zero (rb-245). A goal the live queue has evicted still
    resolves: the lookup answers with the status it ended with (g-115-7310).

    `quiesce_deferred` is the list of goal ids frozen on
    `precondition_unmet:fleet_quiesced_window`, which the convention names as an
    independent criterion-(b) trigger.

    `defer_text` maps those ids to their defer_reason. The master marked in
    `markdown` never counts, and with exactly one master marked and the text
    supplied, only goals whose defer NAMES the master count; the rest are listed
    as `unregistered_quiesce_mentions`, not counted.
    """
    goal_status = goal_status or {}
    quiesce_deferred = quiesce_deferred or []
    rows, problems = parse_manifest(markdown)

    # CRITERION (b) MEMBERSHIP. The defer scan matches words, and two kinds of
    # match each hold criterion (b) true for as long as they exist -- a GO that
    # never ends, and the sweep notifies the owner on every GO. Measured
    # 2026-11-23, 4 frozen goals: one was the MASTER, whose own defer waits for
    # the owner to set the window date (it is the window, not work waiting on
    # one); one was a 5,280-char defer that named ANOTHER deployment's quiesced
    # window in passing. The registration convention makes every member's defer
    # name the master, so with a master marked, members are the matches that name
    # it: the registration gate's own predicate, not a narrower one (guard-1802).
    # A match that does not name the master is LISTED, never dropped -- a goal
    # nobody registered, or a mention not about this window; only a reader can
    # say which. No marker, or an ambiguous one: every match counts, as before.
    masters = parse_master_markers(markdown)
    master = masters[0] if len(masters) == 1 else None
    counted: List[str] = []
    unregistered: List[str] = []
    for g in quiesce_deferred:
        if not g or g == master:
            continue
        text = (defer_text or {}).get(g)
        if master and text is not None and not re.search(
                r"\b" + re.escape(master) + r"\b", text):
            unregistered.append(g)
        else:
            counted.append(g)  # no text is no evidence it is incidental
    master_info = {
        "marker": "one" if master else ("ambiguous" if masters else "absent"),
        "ids": masters,
        "goal_id": master,
        "frozen_not_counted": bool(master) and master in quiesce_deferred,
    }

    # THE MANIFEST COULD NOT BE READ. A header that does not name every column, or a
    # row narrower than its header, would be scored by guessing which cell is which,
    # and a guess reads the wrong cell as the readiness claim without a word
    # (). Refuse, and say which table.
    if problems:
        return _cannot_evaluate(
            len(rows),
            "the manifest could not be read: " + "; ".join(problems)
            + ". Refusing to score rather than guess which cell is which.",
            counted, master_info, unregistered)

    # WHOLESALE-LOOKUP-FAILURE GUARD. Individually, an absent goal is "unknown,
    # not terminal" -- deliberate, see the docstring. But if the manifest names
    # goals and NOT ONE resolved, the lookup did not find nothing: it FAILED, and
    # treating that as "nothing is terminal" silently counts every stale row.
    # Measured on this file's own first version (fresh-eyes probe, 2026-08-13):
    # simulating that failure moved 5 ready rows/95 min -> 7 rows/115 min, HID
    # BOTH stale rows, and still printed GO -- indistinguishable from a healthy
    # run, and it re-enables the very "call a window for already-done work"
    # failure this module exists to prevent.
    # Same shape as the learning-routing incident (CLAUDE.md): an empty id-set
    # silently licensed 17,466 nullings. The general fix is identical -- an
    # unloadable corpus makes the question UNEVALUABLE, never answered-in-the-
    # permissive-direction. So: refuse to score, rather than score optimistically.
    named = [r["goal_id"] for r in rows if r["goal_id"]]
    if named and not goal_status:
        return _cannot_evaluate(
            len(rows),
            (
                f"status lookup returned NOTHING for all {len(named)} goal(s) named by the "
                f"manifest -- the lookup failed rather than finding nothing. Refusing to "
                f"score: with an empty status map every stale row counts and the batch "
                f"inflates silently."
            ),
            counted, master_info, unregistered)

    ready: List[Dict[str, Any]] = []
    stale: List[Dict[str, Any]] = []
    tombstoned: List[Dict[str, Any]] = []
    not_ready: List[Dict[str, Any]] = []
    unverifiable: List[Dict[str, Any]] = []
    unscoreable: List[Dict[str, Any]] = []

    for r in rows:
        if r["done"]:
            tombstoned.append(r)
            continue
        if not r["ready_claimed"]:
            not_ready.append(r)
            continue
        gid = r["goal_id"]
        live = goal_status.get(gid) if gid else None
        if not live:
            # Fail toward NOT-ready: nothing can show this row's work has not
            # already run (see the docstring).
            r["unverifiable_reason"] = (
                "goal id resolves to no record" if gid else "no goal id")
            unverifiable.append(r)
            continue
        r["live_status"] = live.get("status")
        if str(live.get("status")) in TERMINAL:
            stale.append(r)
            continue
        r["live_priority"] = live.get("priority")
        if r["est_minutes"] is None:
            unscoreable.append(r)
        ready.append(r)

    total_minutes = sum(r["est_minutes"] or 0 for r in ready)
    crit_a = total_minutes >= BATCH_FLOOR_MINUTES

    high_rows = [r for r in ready if str(r.get("live_priority", "")).upper() == "HIGH"]
    crit_b_defer = counted
    crit_b = bool(high_rows) or bool(crit_b_defer)

    reasons: List[str] = []
    if crit_b:
        if high_rows:
            reasons.append(
                "criterion (b): HIGH-priority ready item(s) "
                + ", ".join(f"{r['qid']}({r['goal_id']})" for r in high_rows)
            )
        if crit_b_defer:
            reasons.append(
                f"criterion (b): {len(crit_b_defer)} goal(s) whose defer_reason "
                f"names a quiesced window ({', '.join(crit_b_defer)})"
            )
    if crit_a:
        reasons.append(
            f"criterion (a): {total_minutes} min ready >= {BATCH_FLOOR_MINUTES} min floor"
        )
    if not reasons:
        reasons.append(
            f"hold: {total_minutes} min ready < {BATCH_FLOOR_MINUTES} min floor "
            f"and no HIGH ready item or quiesce-deferred goal"
        )
    # Appended AFTER the hold line, so a HOLD still states its own reason.
    if master_info["frozen_not_counted"]:
        reasons.append(f"master {master} not counted (it is the window, not a member)")
    if unregistered:
        reasons.append(
            f"{len(unregistered)} goal(s) mention a quiesced window without naming "
            f"master {master}, not counted -- register any that wait on this window "
            f"({', '.join(unregistered)})"
        )
    if master_info["marker"] == "ambiguous":
        reasons.append(
            f"quiet-window-master marker names {len(masters)} goals "
            f"({', '.join(masters)}): no master excluded"
        )

    return {
        "verdict": "GO" if (crit_a or crit_b) else "HOLD",
        "criterion_a": crit_a,
        "criterion_b": crit_b,
        "total_ready_minutes": total_minutes,
        "batch_floor_minutes": BATCH_FLOOR_MINUTES,
        "reason": "; ".join(reasons),
        "counts": {
            "rows_parsed": len(rows),
            "ready": len(ready),
            "stale_row": len(stale),
            "tombstoned": len(tombstoned),
            "not_ready": len(not_ready),
            "unverifiable": len(unverifiable),
            "unscoreable_estimate": len(unscoreable),
        },
        "ready": [
            {k: r.get(k) for k in ("qid", "goal_id", "est_minutes", "live_status", "live_priority")}
            for r in ready
        ],
        # Named, never silently dropped: a row the manifest calls ready whose goal
        # has already gone terminal is the manifest lagging reality, and that lag
        # is itself the finding (it recurred within one day on 2026-08-11).
        "stale_row": [
            {k: r.get(k) for k in ("qid", "goal_id", "live_status", "est_minutes")}
            for r in stale
        ],
        # Named, never silently counted or dropped: a ready claim nothing can
        # check ().
        "unverifiable": [
            {"qid": r["qid"], "goal_id": r["goal_id"], "est_minutes": r["est_minutes"],
             "reason": r["unverifiable_reason"]}
            for r in unverifiable
        ],
        "unscoreable_estimate": [
            {"qid": r["qid"], "goal_id": r["goal_id"], "est_raw": r["est_raw"]}
            for r in unscoreable
        ],
        "quiesce_deferred_goals": crit_b_defer,
        "master": master_info,
        "unregistered_quiesce_mentions": unregistered,
    }


# ---------------------------------------------------------------------------
# THE I/O EDGE (). Everything above is pure; everything below reads the
# goal store and writes the stamp. It lives here and not in the shell wrapper so a
# test can drive it with a stub query: the wrapper's embedded python used to be
# exercised only by grepping its text, which says nothing about what it does when
# a query fails (guard-1943).
# ---------------------------------------------------------------------------

# The non-terminal statuses the defer scan reads.
SCANNED_STATUSES = ("pending", "blocked", "in-progress")

STAMP_TARGET_NOT_FOUND = (
    "STAMP TARGET NOT FOUND (sentinel absent, or the line after it is not a "
    f"'{STAMP_LINE_PREFIX}' line) -- verdict line not written (checker refuses to "
    "create its own write target)"
)

# A goal-store query: an argument list in, (exit code, stdout) out.
Query = Callable[[List[str]], Tuple[int, str]]


def _bash_query(script: str) -> Query:
    # Imported here, not at the top: only the command-line path shells out, and the
    # other reader of this module (host-reboot-check) needs no bash resolver.
    from _runtime_bash import bash_cmd  # guard-580: never a bare "bash" argv

    def run(args: List[str]) -> Tuple[int, str]:
        p = subprocess.run(
            bash_cmd(script, *args), stdin=subprocess.DEVNULL, capture_output=True,
            text=True, encoding="utf-8", errors="replace")
        return p.returncode, p.stdout
    return run


def _json_list(rc: int, text: str) -> Optional[list]:
    """The list a query printed, or None when it did not print one: a non-zero exit,
    text that is not JSON, or JSON that is not a list."""
    if rc != 0:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, list) else None


def gather_goal_state(goal_ids: List[str], query: Query) -> Dict[str, Any]:
    """The live status of the goals the manifest names, and the goals frozen on a window.

    A query that failed, or printed anything but a list of goal records, is a FAILURE
    named in "failures", never an empty answer (rb-245). The shell gave a failed scan
    the same treatment as a scan that found nothing, so a partial read could flip a
    standing GO to HOLD and re-arm its report (g-115-15761). An EMPTY list for one
    goal id is a real answer -- no such record -- and is not a failure.

    Per-goal lookups and not a derivation from the scans: absence from a non-terminal
    dump cannot separate "completed" from "unreadable", and the evaluator treats those
    oppositely (a stale row against an unknown one).
    """
    status: Dict[str, Dict[str, Any]] = {}
    deferred: List[str] = []
    defer_text: Dict[str, str] = {}
    failures: List[str] = []
    scanned = 0

    def fail(why: str) -> None:
        if why not in failures:
            failures.append(why)

    for gid in goal_ids:
        arr = _json_list(*query(["--goal-field", "id", gid, "--full"]))
        if arr is None:
            fail(f"goal lookup {gid}")
        elif arr:
            g = arr[0]
            if isinstance(g, dict) and g.get("goal_id"):
                # An evicted goal comes back as a tombstone with no `status`, only the
                # status it ended with (). Without that the row reads as open.
                status[g["goal_id"]] = {"status": g.get("status") or g.get("terminal_status"),
                                        "priority": g.get("priority")}
            else:
                fail(f"goal lookup {gid}: unreadable record")
    # SUBSTRING scan over every non-terminal goal, not an exact-match query and not
    # the structured prefix the convention names: --goal-field defer_reason is
    # exact-match, and the goal actually frozen on this window carried prose
    # (measured 2026-08-13). Which substrings is is_quiesce_frozen_defer's to say.
    for s in SCANNED_STATUSES:
        arr = _json_list(*query(["--goal-status", s, "--full"]))
        if arr is None:
            fail(f"scan {s}")
            continue
        for g in arr:
            if not isinstance(g, dict) or not g.get("goal_id"):
                fail(f"scan {s}: record without a goal_id")
                continue
            scanned += 1
            if is_quiesce_frozen_defer(g.get("defer_reason")):
                deferred.append(g["goal_id"])
                # The text lets evaluate() tell a member (its defer names the master)
                # from a passing mention of some other window (2026-11-23).
                defer_text[g["goal_id"]] = g.get("defer_reason") or ""
    return {"status": status, "deferred": deferred, "defer_text": defer_text,
            "scanned": scanned, "failures": failures}


def stamp_convention(conv: Any, stamp: str) -> str:
    """Write the stamp line into the convention and say what happened.

    The file is a synced document with other writers, and the verdict was computed
    from a read made seconds ago, so the stamp goes onto the file AS IT IS NOW: take
    the file's own lock, re-read it, replace the one line, and publish the result
    with one atomic replace. The old path rewrote the text it had read at the start,
    in place -- a lost update for anything edited meanwhile, and a truncated file for
    any reader, or a crash, in the middle of the write (g-115-15761; guard-472,
    rb-100358). The lock serialises stampers and anything else that takes it; a plain
    edit that takes none can still land between the re-read and the replace, a window
    of microseconds where it was minutes. Bytes in and bytes out, so line endings stay
    as found (guard-7127). The write is machine-local on purpose, exactly as before:
    how the stamp then reaches the shared store is the sync layer's business.
    """
    def change(current: str) -> Tuple[str, Optional[str]]:
        updated = apply_stamp(current, stamp)
        if updated is None:
            return STAMP_TARGET_NOT_FOUND, None
        return ("unchanged" if updated == current else "written"), updated

    return _rewrite_convention(conv, change)


def acknowledge_report(conv: Any, key: str) -> str:
    """Stamp a pending GO key as reported, the same locked way the stamp is written."""
    return _rewrite_convention(conv, lambda current: apply_ack(current, key))


def _rewrite_convention(conv: Any, change: Callable[[str], Tuple[str, Optional[str]]]) -> str:
    """Re-read the convention under its lock and publish what `change` makes of it,
    with one atomic replace. `change` returns (outcome, new text or None)."""
    path = Path(conv)
    lock = path.with_suffix(".lock")
    try:
        from _fileops import acquire_lock, release_lock
        from storage_backend import LocalBackend

        acquire_lock(lock)
        try:
            current = path.read_bytes().decode("utf-8")
            outcome, updated = change(current)
            if updated is not None and updated != current:
                LocalBackend().write_bytes(path, updated.encode("utf-8"))
        finally:
            release_lock(lock)
    except Exception as e:  # never let a stamp failure change the verdict
        return "write failed: %s" % e
    return outcome


def _now_iso() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _print_report(res: Dict[str, Any], mode: str) -> None:
    if mode == "json":
        print(json.dumps(res, indent=2))
    elif mode == "quiet":
        if res["verdict"] == "GO" and res["notify"]:
            print("QUIESCE WINDOW RIPE: %s" % res["reason"])
            for r in res["ready"]:
                print("  %s %s (%s min)" % (r["qid"], r["goal_id"] or "-", r["est_minutes"]))
            _print_ack_command(res)
        elif res["verdict"] == "GO":
            print("quiesce ripeness: GO, unchanged since the last stamp (same members and ready rows) "
                  "-- already reported, do not notify again")
    else:
        c = res["counts"]
        print("quiesce ripeness: %s" % res["verdict"])
        print("  reason      : %s" % res["reason"])
        if res["verdict"] == "GO":
            print("  notify      : %s" % ("yes -- new or changed since the last stamp" if res["notify"]
                                          else "no -- same members and ready rows as the last stamp, already reported"))
            _print_ack_command(res)
        print("  ready       : %d row(s), %d min (floor %d)" % (c["ready"], res["total_ready_minutes"], res["batch_floor_minutes"]))
        print("  rows parsed : %d (tombstoned %d, not-ready %d, stale-row %d, unverifiable %d)"
              % (c["rows_parsed"], c["tombstoned"], c["not_ready"], c["stale_row"], c["unverifiable"]))
        for r in res["ready"]:
            print("    READY %s %s %s min %s" % (r["qid"], r["goal_id"] or "-", r["est_minutes"], r["live_status"] or ""))
        for r in res["stale_row"]:
            print("    STALE %s %s -- manifest says ready, goal is %s" % (r["qid"], r["goal_id"], r["live_status"]))
        for r in res["unverifiable"]:
            print("    UNVERIFIABLE %s %s -- manifest says ready, not counted: %s" % (r["qid"], r["goal_id"] or "-", r["reason"]))
        for r in res["unscoreable_estimate"]:
            print("    NO-EST %s %s -- %r" % (r["qid"], r["goal_id"], r["est_raw"]))
        if res["quiesce_deferred_goals"]:
            print("  quiesce-frozen goals: %s (counted)" % ", ".join(res["quiesce_deferred_goals"]))
        m = res["master"]
        if m["frozen_not_counted"]:
            print("  master      : %s, frozen on its own window -- not counted" % m["goal_id"])
        for g in res["unregistered_quiesce_mentions"]:
            print("    UNREGISTERED %s -- mentions a quiesced window, does not name master %s; not counted" % (g, m["goal_id"]))
        if m["marker"] == "ambiguous":
            print("  master      : marker names %s -- no master excluded" % ", ".join(m["ids"]))


def _print_ack_command(res: Dict[str, Any]) -> None:
    if res.get("ack_command"):
        print("  until this is run the next check reports the same GO again. After the owner "
              "notification is confirmed sent: %s" % res["ack_command"])


def _run(argv: List[str], query: Optional[Query], now: Optional[Callable[[], str]]) -> int:
    mode, update, conv, script, ack = "human", False, None, None, None
    it = iter(argv)
    for a in it:
        if a == "--json":
            mode = "json"
        elif a == "--quiet":
            mode = "quiet"
        elif a == "--update-verdict":
            update = True
        elif a == "--conv":
            conv = next(it, None)
        elif a == "--query-script":
            script = next(it, None)
        elif a == "--ack-report":
            ack = next(it, "")
    if not conv or not Path(conv).is_file():
        print("quiesce-ripeness: convention not found: %s" % conv, file=sys.stderr)
        return 2
    if ack is not None:
        if not ack:
            print("quiesce-ripeness: --ack-report needs the key the GO report printed", file=sys.stderr)
            return 2
        outcome = acknowledge_report(conv, ack)
        if outcome in (ACK_DONE, ACK_ALREADY):
            print("quiesce ripeness: %s -- this GO is not reported again until it changes" % outcome)
            return 0
        if outcome == ACK_NOT_PENDING:
            print("quiesce ripeness: nothing acknowledged -- no report is waiting on that key; "
                  "the next check reports the current GO")
            return 1
        print("quiesce-ripeness: acknowledgement failed: %s" % outcome, file=sys.stderr)
        return 2
    if query is None:
        if not script:
            print("quiesce-ripeness: --query-script is required", file=sys.stderr)
            return 2
        query = _bash_query(script)
    md = Path(conv).read_text(encoding="utf-8")

    # Parsing is the pure module's job, so the id list and the later scoring can
    # never disagree about which rows exist.
    ids = sorted({r["goal_id"] for r in parse_rows(md) if r["goal_id"]})
    state = gather_goal_state(ids, query)
    failures, scanned = state["failures"], state["scanned"]
    res = evaluate(md, state["status"], state["deferred"], state["defer_text"])
    res["defer_scan"] = {"non_terminal_scanned": scanned, "quiesce_frozen": state["deferred"]}

    # A READ THAT FAILED IS NOT A READ THAT FOUND NOTHING. A scan or lookup that
    # failed can only HIDE evidence: a frozen member in the scan that failed, a row's
    # goal in the lookup that failed. So a GO that survives it is still a GO and is
    # still reported, but a HOLD from it may be false, and is no verdict at all: it
    # is CANNOT-EVALUATE (exit 2), and never stamped as a HOLD. notify_decision then
    # carries the last sound key, so the next sound run still sees what was already
    # reported. Only a scan that read zero goals used to count as degraded, which let
    # a PARTIAL read flip a standing GO to HOLD, replace its key, and re-arm the
    # report ().
    degraded = bool(failures) or scanned == 0
    if degraded:
        if failures:
            res["defer_scan"]["warning"] = (
                "read incomplete (%s) -- criterion (b) and goal status are UNEVALUATED "
                "where a read failed, not clean" % "; ".join(failures))
            res["read_failures"] = failures
        else:
            res["defer_scan"]["warning"] = (
                "scan read 0 goals -- criterion (b) defer leg is UNEVALUATED, not clean")
        if res["verdict"] == "HOLD":
            res = dict(
                res, verdict="CANNOT-EVALUATE",
                reason="read incomplete (%s) -- a HOLD from a partial read can hide a GO, so none "
                       "is given" % ("; ".join(failures) or "the defer scan read 0 goals"))

    # ---- notify: a GO is reported once, then again only when it changes --------
    prev_key = previous_report_key(md)
    notify, stamp_key = notify_decision(res, prev_key, degraded=degraded)
    # The sweep sends the notification after this run, so a reported GO's key waits
    # as pending until --ack-report (). A read that cannot be trusted
    # leaves both keys as it found them.
    pending, held = pending_report_key(md), None
    if not degraded and res["verdict"] != "CANNOT-EVALUATE":
        held = stamp_key if notify else None
        pending, stamp_key = held, (prev_key if notify else stamp_key)
    res["notify"] = notify
    res["report_key"] = stamp_key
    res["pending_report_key"] = pending
    res["previous_report_key"] = prev_key

    # ---- stamp: written on GO **and** HOLD --------------------------------------
    # The hold case is the load-bearing one. Skipping it would restore the exact
    # ambiguity this wiring closed: a never-wired evaluator and a standing hold both
    # leave the file untouched, and nothing tells them apart.
    if update:
        res["stamp"] = stamp_convention(conv, render_stamp(res, (now or _now_iso)(), stamp_key, pending))
        if held and res["stamp"] in ("written", "unchanged"):
            res["ack_command"] = "bash core/scripts/quiesce-ripeness-check.sh --ack-report '%s'" % held

    _print_report(res, mode)
    if mode != "json" and "stamp" in res and res["stamp"] not in ("written", "unchanged"):
        print("  stamp       : %s" % res["stamp"], file=sys.stderr)
    # A defer scan that read NOTHING must be LOUD in every mode, not only in the JSON
    # payload: --quiet is the mode the recurring lane runs in, so a warning visible
    # only in --json is a warning nobody sees.
    w = res.get("defer_scan", {}).get("warning")
    if w:
        print("  defer-scan  : %s" % w, file=sys.stderr)
    if res["verdict"] == "CANNOT-EVALUATE":
        print("quiesce-ripeness: CANNOT EVALUATE -- %s" % res["reason"], file=sys.stderr)
        return 2
    return 0 if res["verdict"] == "GO" else 1


def main(argv: Optional[List[str]] = None, query: Optional[Query] = None,
         now: Optional[Callable[[], str]] = None) -> int:
    """Gather, evaluate, stamp, report. The exit code is the contract: 0 ripe (GO),
    1 not ripe (HOLD), 2 could not evaluate. A crash is 2 as well, never the 1 a
    Python traceback exits with, which is the contract's healthy HOLD (g-115-15761)."""
    try:
        return _run(sys.argv[1:] if argv is None else list(argv), query, now)
    except Exception:
        traceback.print_exc()
        print("quiesce-ripeness: CANNOT EVALUATE -- unexpected error (traceback above)",
              file=sys.stderr)
        return 2
