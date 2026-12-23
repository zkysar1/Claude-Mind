"""Base-less tail-append union for the six dated-entry readings ledgers ().

Lives beside coordination_merge rather than in it, as _section_merge does for the
tree-node handler: coordination_merge.py is 6,000+ lines, and its two segment-name
guards (test_coordination_merge.py) forbid the ISO-date shape anywhere in that
file's text, which this handler needs for a different concept (an entry's date).
coordination_merge imports ``merge_readings_ledger`` and registers the six
basenames; nothing here touches the filesystem or the registry. Stdlib only.
"""
import re
from typing import List, Optional

# An entry opens at a Markdown heading, or a top-level bullet, that carries an ISO
# date. Sub-headings carry none, which keeps them inside their entry: 401 of the
# 428 "### " lines in fresh-eyes-shard-readings are undated sub-headings that
# repeat in every entry (counted 2026-11-02, ).
_LEDGER_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_LEDGER_HEADING_RE = re.compile(r"(#{1,6})[ \t]")
_LEDGER_BULLET_RE = re.compile(r"- \*\*\d{4}-\d{2}-\d{2}")
_LEDGER_FENCE_RE = re.compile(r"[ \t]*(?:```|~~~)")
_LEDGER_STAMP_RE = re.compile(r"(\d{4}-\d{2}-\d{2})(?:[T ](\d{2}):(\d))?")
# A line is the text up to and including "\n". NOT str.splitlines(), which also
# breaks on \x0b \x0c \x1c-\x1e \x85 U+2028 and U+2029: any of them can sit inside a
# reading and would cut a line, and so a heading test, mid-text.
_LEDGER_LINE_RE = re.compile(r"[^\n]*\n|[^\n]+")
_LEDGER_BULLET_LEVEL = 7  # deeper than any heading, so a bullet-led tail also splits on headings
# Two entries are VERSIONS of one when they share at least _MIN_SHARED of their
# body lines of _LONG_LINE characters or more, and at least _SHARE of the smaller
# entry's. Measured 2026-11-02 over 1,000+ pairs of nearby entries across the six
# ledgers: distinct entries top out at 24% (boilerplate such as "NOT DONE, stated
# so it is not read as clean:" and table headers recur), so 50% sits well clear
# of them; a finalised copy of one entry shares nearly every line. A flat "any
# shared long line" rule refused 34% and 46% of the real pairs in two ledgers
# ().
_LEDGER_LONG_LINE = 40
_LEDGER_SAME_ENTRY_MIN_SHARED = 2
_LEDGER_SAME_ENTRY_SHARE = 0.5


def _ledger_entry_level(line: str) -> Optional[int]:
    """Heading level 1-6 for a dated heading, 7 for a dated top-level bullet,
    None for any other line."""
    m = _LEDGER_HEADING_RE.match(line)
    if m is not None:
        return len(m.group(1)) if _LEDGER_DATE_RE.search(line) else None
    return _LEDGER_BULLET_LEVEL if _LEDGER_BULLET_RE.match(line) else None


def _ledger_opening(tail: List[str]) -> Optional[int]:
    """Entry level of the first non-blank line of a tail: 0 for an all-blank
    tail, None when that line does not OPEN an entry (the divergence is inside
    an existing one)."""
    for line in tail:
        if line.strip():
            return _ledger_entry_level(line)
    return 0


def _ledger_units(tail: List[str], top: int) -> List[str]:
    """Split the lines after the common prefix into whole entries, each ending in
    exactly one newline. An entry runs from its opener to the next opener of level
    ``top`` or shallower, so "### " sub-sections stay inside a "## " entry.

    ``top`` is the deeper of the two tails' opening levels, one value for both
    sides. Taking each tail's own would let a merged tail that opens on a "## "
    entry swallow the "### " entry after it, and the next sweep would then refuse
    it against its twin.

    Fence state counts from the tail start, never from the top of the file:
    strategic-scan-readings has carried an ODD fence count since merge 10069ea4c0
    (g-115-10127), which would invert the state for every tail. An unbalanced
    fence inside a tail can only glue two entries into one unit, and a glued unit
    mismatches its twin on the other side and is refused."""
    units: List[str] = []
    cur: List[str] = []
    in_fence = False
    for line in tail:
        if not cur and not line.strip():
            continue
        if _LEDGER_FENCE_RE.match(line):
            in_fence = not in_fence
        elif cur and not in_fence:
            level = _ledger_entry_level(line)
            if level is not None and level <= top:
                units.append("".join(cur).rstrip() + "\n")
                cur = []
        cur.append(line)
    if cur:
        units.append("".join(cur).rstrip() + "\n")
    return units


def _ledger_order(unit: str):
    """Sort key: the opener's date and ten-minute bucket, then the text. Both
    are content, so every box sorts the same set the same way."""
    m = _LEDGER_STAMP_RE.search(unit.split("\n", 1)[0])
    return (m.groups(default="") if m else ("", "", ""), unit)


def _ledger_long_lines(unit: str) -> set:
    """Body lines (opener excluded) long enough to be an entry's own text. A
    sub-heading names a part and repeats in every entry by construction
    ("### Own-row finding and belief (2.6, 2.6c)" in fresh-eyes-shard-readings,
    g-115-13304), so it is not the text."""
    out = set()
    for line in unit.split("\n")[1:]:
        line = line.strip()
        if (len(line) >= _LEDGER_LONG_LINE and not line.startswith("#")
                and any(c.isalnum() for c in line)):
            out.add(line)
    return out


def _ledger_versions_of_one(units_a, units_b) -> bool:
    """True when an entry of units_a and an entry of units_b are two versions of
    one entry: they share most of their long body lines."""
    long_b = [_ledger_long_lines(u) for u in units_b]
    for unit in units_a:
        long_a = _ledger_long_lines(unit)
        for other in long_b:
            shared = len(long_a & other)
            if (shared >= _LEDGER_SAME_ENTRY_MIN_SHARED
                    and shared >= _LEDGER_SAME_ENTRY_SHARE * min(len(long_a), len(other))):
                return True
    return False


def merge_readings_ledger(ours: bytes, theirs: bytes):
    """Union of two concurrent appends to a dated-entry ledger ().

    WHY THIS EXISTS. g-115-10047 moved six evidence ledgers out of core/config
    into world/readings and dropped their ``merge=ayoai-append-ledger`` git
    routing. Under own-cloud the equivalent is a handler here, and there was none:
    the first concurrent pair of appends froze a mirror for 65 sweeps (2026-10-25),
    then again 10-28, 10-29 and 10-31, each repaired by hand on the box that lost.

    THE MODEL is the git driver's (git-merge-append-ledger.py, g-115-10127), minus
    the base it gets and this contract does not. That driver stands the longest
    shared LINE prefix in for the base on add/add; so does this. Each side is that
    prefix plus a tail, and when both tails are whole new entries the answer is the
    prefix followed by the union of their entries, oldest opener first, so a reader
    of the last entry gets the newest. Sorting is by opener date and ten-minute
    bucket, then text, so ``merge(a, b)`` and ``merge(b, a)`` are byte-identical.

    NOT a "### "-keyed section union, which is what the goal first proposed. The
    six ledgers do not share a shape (measured 2026-11-02, g-115-13304):
    fresh-eyes-shard and replay-instrument open entries at "## " with "### "
    sub-sections, felt-sense mixes "## " and "### " openers, strategic-scan mixes
    dated "### " and "## ", run-full-suite-baselines uses "### ", and
    completion-report-coverage has no heading at all (dated top-level bullets).
    git-merge-append-ledger.py (g-115-10127) records the same finding from real
    history: a driver keyed on "## " sections conflicted on 5/5, 15/16 and 28/30
    concurrent-append pairs of three of these ledgers.

    REFUSES, returning None (the backend keeps its safe-freeze, the status quo),
    whenever the pair is not a pure append of whole entries:
      * a side that will not decode as UTF-8, never read as empty;
      * a tail that does not open at an entry: one side edited or extended an
        entry that already existed, which a base-less merge cannot tell from the
        other side's append;
      * the same opening line on both sides with different bodies, never
        coalesced (the 2026-10-29 specimen, g-115-13304, would land here had only
        its body moved);
      * two different entries that share most of their long body lines: the same
        entry in two versions. In the 2026-10-29 specimen (g-115-13304, reported
        by zeta) a peer finalised a section it had already appended, in place,
        which changed the heading's time fields, so a union keyed on the heading
        alone would emit it twice, one copy still holding the STAMPTIME
        placeholder.
    Byte-identical entries on both sides collapse to one, so a second sweep over an
    already-merged store converges instead of freezing on the entries both share.

    RESIDUAL, stated rather than discovered later. The pair carries no base, so an
    entry deleted on one side comes back from the other (guard-1816). None of the
    six has a deleting writer: each skill appends by instruction, the one script
    writer (strategic-scan-world.sh ensure --record) only appends, and
    store-hygiene.yaml names no path under world/readings. And an
    entry rewritten from its heading to its last line, sharing no long line with
    the old copy, reads as a second entry and is kept next to it.

    Separators are rebuilt, not copied: every entry in the merged region is
    followed by exactly one blank line, because each side's own tail starts AFTER
    the shared blank line and a plain concatenation would glue the next heading
    onto the previous entry's last line; the 2026-10-28 hand repair (bravo,
    g-115-13304) had to add exactly that blank line between the two."""
    try:
        a = ours.decode("utf-8")
        b = theirs.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if a == b:
        return ours
    la, lb = _LEDGER_LINE_RE.findall(a), _LEDGER_LINE_RE.findall(b)
    n = 0
    for x, y in zip(la, lb):
        if x != y:
            break
        n += 1
    ta, tb = la[n:], lb[n:]
    if not ta:
        return theirs
    if not tb:
        return ours
    lev_a, lev_b = _ledger_opening(ta), _ledger_opening(tb)
    if lev_a is None or lev_b is None:
        return None
    top = max(lev_a, lev_b)
    sa, sb = set(_ledger_units(ta, top)), set(_ledger_units(tb, top))
    only_a, only_b = sa - sb, sb - sa
    if ({u.split("\n", 1)[0].strip() for u in only_a}
            & {u.split("\n", 1)[0].strip() for u in only_b}):
        return None
    if _ledger_versions_of_one(only_a, only_b):
        return None
    out = "".join(la[:n])
    for unit in sorted(sa | sb, key=_ledger_order):
        if out and not out.endswith("\n\n"):
            out += "\n" if out.endswith("\n") else "\n\n"
        out += unit
    return out.encode("utf-8")
