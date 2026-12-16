"""Extract structured `deferred_until` date from a defer_reason narrative.

Daemon-safe extraction (PR 7e/3) — pure `extract(text, now=None)` function
plus constants. Used by:
  - aspirations.py:_extract_defer_date (CLI path, now imports directly)
  - mind_api/src/endpoints/aspirations_write.py (daemon update_goal)
  - defer-date-extractor.py CLI shim

Reads a defer_reason narrative ("Not before 2026-07-14", "after July 14,
2026", "in 7 days") and returns the implied future ISO 8601 timestamp
suitable for `deferred_until`. Earliest future match wins (most
conservative defer). No match → matched=False.

Origin: LifingPolls plan item 5 (2026-05-08). Auto-pairs narrative defers
with structured time gates so goal-selector and aspirations-precheck can
act on them mechanically.

Daemon safety: pure function. No I/O, no env reads. `now` is injectable
for deterministic tests.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Optional

from _dt import parse_naive_iso  # type: ignore  (shared tz-stripping naive-ISO parse, guard-1398)


# ---- Constants -----------------------------------------------------------

# Month name → number lookup. Includes 3-letter abbreviations. Case-
# insensitive matching at use site.
MONTHS = {
    "january": 1, "jan": 1,
    "february": 2, "feb": 2,
    "march": 3, "mar": 3,
    "april": 4, "apr": 4,
    "may": 5,
    "june": 6, "jun": 6,
    "july": 7, "jul": 7,
    "august": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10,
    "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}

# Relative-time multipliers (in days). "month" intentionally ~30 —
# narrative dates are not surveying-grade, and 30 is the standard
# accounting month for "in N months" estimates. "year" is 365.
RELATIVE_UNITS = {
    "day": 1, "days": 1,
    "week": 7, "weeks": 7,
    "month": 30, "months": 30,
    "year": 365, "years": 365,
}


# ---- Patterns ------------------------------------------------------------

# Compiled regex patterns, ordered by specificity. First match wins.
# : an optional time of day (T or space, HH:MM[:SS][.fff][Z]) is part of the
# match, so "2026-09-28T11:22:47Z" matches (the T was a word character and killed the
# trailing \b) and keeps its time instead of collapsing to midnight.
ISO_DATE = re.compile(
    r"\b(?P<year>20\d{2})-(?P<month>\d{1,2})-(?P<day>\d{1,2})"
    r"(?:[T ](?P<hour>[01]?\d|2[0-3]):(?P<minute>[0-5]\d)(?::(?P<second>[0-5]\d))?(?:\.\d+)?Z?)?\b"
)

# "July 14, 2026" / "Jul 14 2026" / "14 July 2026"
MONTH_DAY_YEAR = re.compile(
    r"\b(?P<month>january|jan|february|feb|march|mar|april|apr|may|june|jun|"
    r"july|jul|august|aug|september|sep|sept|october|oct|november|nov|"
    r"december|dec)\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?,?\s+(?P<year>20\d{2})\b",
    re.IGNORECASE,
)
DAY_MONTH_YEAR = re.compile(
    r"\b(?P<day>\d{1,2})(?:st|nd|rd|th)?\s+(?P<month>january|jan|february|feb|"
    r"march|mar|april|apr|may|june|jun|july|jul|august|aug|september|sep|sept|"
    r"october|oct|november|nov|december|dec),?\s+(?P<year>20\d{2})\b",
    re.IGNORECASE,
)

# "in 7 days", "in 2 weeks", "in 3 months"
RELATIVE_IN_N = re.compile(
    r"\bin\s+(?P<n>\d+)\s+(?P<unit>days?|weeks?|months?|years?)\b",
    re.IGNORECASE,
)

# "next week", "next month", "next year"
RELATIVE_NEXT = re.compile(
    r"\bnext\s+(?P<unit>week|month|year)\b",
    re.IGNORECASE,
)

# "tomorrow"
RELATIVE_TOMORROW = re.compile(r"\btomorrow\b", re.IGNORECASE)


# ---- Due-date disambiguation () --------------------------------
#
# A date governed by DUE-BY language ("by 2026-11-02", "submit by X",
# "X deadline") is a DUE date — work must happen BEFORE it — NOT a
# start-after date. Storing such a date as `deferred_until` inverts the
# semantics: it freezes the goal until its own deadline. Near-miss:
#  (ARC final-submission) sat frozen on deferred_until=2026-11-02
# extracted from "submit ... by the 2026-11-02 deadline".
#
# Only ABSOLUTE dates are guarded — relative phrasings ("in 7 days",
# "next week", "tomorrow") are inherently start-after and cannot be
# governed by a due-by preposition. Start-after markers ("until", "after",
# "not before", "from") are deliberately NOT in the due-set, so the
# module's intended inputs ("Not before 2026-07-14", "after July 14, 2026",
# "Defer until 14 March 2027") keep matching.

# A due-preposition immediately preceding the date (window ENDS with it).
# : the opener is a letter/digit lookbehind, not \b, so `resolves_by` / `expires_by` /
# `due_by` (underscore is a word character: no \b before `by`) read as due-by, and an optional
# colon may sit between the preposition and the date (`resolves_by: 2026-12-11`).
_DUE_BEFORE = re.compile(
    r"(?<![A-Za-z0-9])(?:by|due(?:\s+by)?|submit(?:ted)?\s+by|complete[d]?\s+by|"
    r"finish(?:ed)?\s+by|ship\s+by|deliver(?:ed)?\s+by|"
    r"no\s+later\s+than|nlt):?\s+(?:the\s+)?$",
    re.IGNORECASE,
)
# "deadline" immediately following the date (window STARTS with it).
_DUE_AFTER = re.compile(r"^\W*deadline\b", re.IGNORECASE)


def _is_due_context(text: str, start: int, end: int) -> bool:
    """True if the date at text[start:end] is governed by due-date language
    ("by X", "X deadline") rather than start-after language ("until X",
    "after X", "not before X"). Such a date is a due date and MUST NOT
    become a deferred_until. See g-115-1783."""
    before = text[max(0, start - 30):start]
    after = text[end:end + 15]
    return bool(_DUE_BEFORE.search(before) or _DUE_AFTER.match(after))


# ---- Safety-net disambiguation () -----------------------------
#
# A precondition_unmet defer names its safety NET: the latest moment the wait may
# last ("net 2026-12-20T17:40Z", "safety net 2026-12-22", "a 2026-12-18 net"). The
# stored wait enforces the net itself. Copied into deferred_until it became a
# NOT-BEFORE: goal-selector and precondition-defer-recheck skip a goal while
# deferred_until is in the future, so a wait that passed early could not wake it
# (measured 2026-11-29 on four goals, 2026-12-14 on eleven).
#
# Only a date the text NAMES as the net is skipped: the word "net" just before it
# (optional colon) or just after it, with only whitespace between. Every other date
# in the reason ("re-census at/after X", "until X") still pairs, so a measured time
# window keeps its gate. "network", "subnet" and "X (net Y)" leave X alone.
_NET_BEFORE = re.compile(r"(?<![A-Za-z0-9])net:?\s+$", re.IGNORECASE)
_NET_AFTER = re.compile(r"^\s+(?:safety\s+)?net\b", re.IGNORECASE)


def _is_net_context(text: str, start: int, end: int) -> bool:
    """True if the date at text[start:end] is named as a safety net ("net X",
    "X net"): an upper bound on a wait, never a not-before. See g-378-17293."""
    return bool(_NET_BEFORE.search(text[max(0, start - 30):start])
                or _NET_AFTER.match(text[end:end + 15]))


# ---- Extraction ----------------------------------------------------------

def extract(text: str, now: Optional[datetime] = None) -> dict:
    """Extract earliest matching future date from text.

    Returns:
        {"matched": bool,
         "deferred_until": str | None,    # ISO 8601 if matched
         "pattern": str | None,           # which pattern fired
         "match_text": str | None}        # the substring that matched
    """
    if now is None:
        now = datetime.now()
    text = text or ""

    # Try patterns in order of specificity. Absolute dates first (highest
    # signal), then relative.
    matches: list[tuple[datetime, str, str]] = []

    for m in ISO_DATE.finditer(text):
        # : skip due-by dates ("by X", "X deadline") — they are
        # due dates, not start-after dates, and must not become deferred_until.
        # : skip a date named as a safety net ("net X") the same way.
        if (_is_due_context(text, m.start(), m.end())
                or _is_net_context(text, m.start(), m.end())):
            continue
        try:
            dt = datetime(
                int(m.group("year")), int(m.group("month")),
                int(m.group("day")), int(m.group("hour") or 0),
                int(m.group("minute") or 0), int(m.group("second") or 0))
            if dt > now:
                matches.append((dt, "iso_date", m.group(0)))
        except ValueError:
            continue

    for m in MONTH_DAY_YEAR.finditer(text):
        if (_is_due_context(text, m.start(), m.end())
                or _is_net_context(text, m.start(), m.end())):
            continue
        mo = MONTHS.get(m.group("month").lower())
        if mo is None:
            continue
        try:
            dt = datetime(int(m.group("year")), mo, int(m.group("day")))
            if dt > now:
                matches.append((dt, "month_day_year", m.group(0)))
        except ValueError:
            continue

    for m in DAY_MONTH_YEAR.finditer(text):
        if (_is_due_context(text, m.start(), m.end())
                or _is_net_context(text, m.start(), m.end())):
            continue
        mo = MONTHS.get(m.group("month").lower())
        if mo is None:
            continue
        try:
            dt = datetime(int(m.group("year")), mo, int(m.group("day")))
            if dt > now:
                matches.append((dt, "day_month_year", m.group(0)))
        except ValueError:
            continue

    for m in RELATIVE_IN_N.finditer(text):
        n = int(m.group("n"))
        # Normalize plural so the lookup key always matches dict membership.
        # The RELATIVE_IN_N regex restricts unit to days?|weeks?|months?|
        # years?, and RELATIVE_UNITS holds both forms — so the normalized
        # key is ALWAYS in the dict. Do not add a fallback; an unreachable
        # fallback would hide typos in this regex during future edits.
        unit = m.group("unit").lower().rstrip("s") + ("s" if n != 1 else "")
        dt = now + timedelta(days=n * RELATIVE_UNITS[unit])
        matches.append((dt, "relative_in_n", m.group(0)))

    for m in RELATIVE_NEXT.finditer(text):
        # RELATIVE_NEXT regex is week|month|year — singulars only — and all
        # three are RELATIVE_UNITS keys. Direct lookup is total; do not add
        # a fallback (see RELATIVE_IN_N above for the reasoning).
        unit = m.group("unit").lower()
        dt = now + timedelta(days=RELATIVE_UNITS[unit])
        matches.append((dt, "relative_next", m.group(0)))

    for m in RELATIVE_TOMORROW.finditer(text):
        dt = now + timedelta(days=1)
        matches.append((dt, "relative_tomorrow", m.group(0)))

    if not matches:
        return {"matched": False, "deferred_until": None,
                "pattern": None, "match_text": None}

    # Earliest future date wins (most conservative defer).
    matches.sort(key=lambda x: x[0])
    dt, pattern, match_text = matches[0]
    return {
        "matched": True,
        "deferred_until": dt.strftime("%Y-%m-%dT%H:%M:%S"),
        "pattern": pattern,
        "match_text": match_text,
    }


def regate(existing: object, text: str, now: Optional[datetime] = None) -> dict:
    """Decide what a defer_reason write does to deferred_until ().

    One decision for both writers (aspirations.py cmd_update_goal and the daemon's
    update-goal): rewriting defer_reason over a gate that has already LAPSED used to
    leave it lapsed, so a carefully re-derived defer read as maximal drift.

    Returns {"action": "set"|"replace"|"clear"|"keep"|"none",
             "deferred_until": str | None, "extracted": dict | None}
      none     no gate and no date in the text: nothing to write.
      set      no gate, a future date in the text: auto-pair (unchanged behavior).
      keep     a gate still in the future: caller-supplied wins (unchanged behavior).
      replace  the gate lapsed and the new text carries a future date: that date.
      clear    the gate lapsed and the new text carries none: drop it, so the
               re-derived reason is the only suppressor (defer_reason_timeout_hours).
    A gate that does not parse is left alone (keep).
    """
    if now is None:
        now = datetime.now()
    lapsed = False
    if existing not in (None, ""):
        # Shared parse (guard-1398, ): fromisoformat on a Z-stripped string leaves a
        # +00:00 or -05:00 gate AWARE, and aware <= naive now raises TypeError out of both writers.
        gate = parse_naive_iso(existing)
        if gate is None:
            return {"action": "keep", "deferred_until": str(existing), "extracted": None}
        lapsed = gate <= now
        if not lapsed:
            return {"action": "keep", "deferred_until": str(existing), "extracted": None}
    extracted = extract(text, now)
    if extracted.get("matched"):
        return {"action": "replace" if lapsed else "set",
                "deferred_until": extracted["deferred_until"], "extracted": extracted}
    if lapsed:
        return {"action": "clear", "deferred_until": None, "extracted": extracted}
    return {"action": "none", "deferred_until": None, "extracted": extracted}
