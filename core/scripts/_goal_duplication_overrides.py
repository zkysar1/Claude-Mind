"""Goal-duplication override audit ledger — where its rows live and how to read them.

Every `--override-duplication` use appends one audit row. Storage:
`{WORLD_DIR}/goal-duplication-overrides.jsonl` (legacy: frozen, no box on this
code appends to it) plus one `{WORLD_DIR}/telemetry/goal-duplication-overrides-
YYYY-MM-DD.jsonl` segment per day. `segment_path()` is the one writer rule;
`ledger_paths()` the one reader rule.

WHY SEGMENTS (g-374-17113, routed from g-374-17108). The own-cloud store has no
append primitive, so every append PUTs the WHOLE object. Measured 2026-12-10
(g-374-17108): 161 versions and 2,198,992,651 PUT bytes in 24 h for 112,253 B of
net growth (~19,590x), one ~13.6 MB object re-uploaded per audited override.
Replaying the ledger's own rows (g-374-17113, 2026-12-12) models that day at
1,973,266,536 PUT bytes over the 144 rows the local copy holds, which is 13.70 MB
per PUT against the measured 13.66 MB (0.3% apart), so the model prices the
store. Under day segments the same day costs 7,892,184 PUT bytes (250x less); the
nine days 2026-12-04..12 run 207x to 656x less. A day segment's PUT cost is
bounded by that day's rows, never by the ledger's whole history.

This is NOT a tail PUT. A whole-object store keeps one object per version, so
the floor is each segment's own growth (about 70x the day's net growth on
2026-12-10), not 1x. Only an append-native layout reaches 1x, and that is a new
store format, not this change.

Segments sit under telemetry/ on purpose: `coordination_merge.merge_handler_for`
already routes every `telemetry/**/*.jsonl` to the commutative line-union handler,
so no registry row is needed, and the store is bounded by opening a new dated
file, never by deleting from a union-merged one (a peer's stale copy resurrects
the rows, guard-1816).

This module exists so the writer's file name and the reader's matcher cannot
drift: they are two halves of one contract, and the failure when they drift is
SILENT. The writer keeps producing files the reader does not recognise, so the
report reads a short window and presents it as the whole one (rb-8558, guard-6907).
Same shape as `_productivity_snapshots`, with the exact-date pattern for the same
reason: a sibling that merely shares the stem is excluded by construction.
"""

import datetime as _dt
import re as _re
from pathlib import Path as _Path

LEGACY_NAME = "goal-duplication-overrides.jsonl"
SEGMENT_DIR = "telemetry"

# EXACT segment shape, never a `goal-duplication-overrides-*` prefix glob.
_SEGMENT_RE = _re.compile(r"^goal-duplication-overrides-\d{4}-\d{2}-\d{2}\.jsonl$")


def segment_name(day=None):
    """Basename of the segment covering `day` (a date; default today).

    Dates are UTC wall clock (TZ=UTC fleet-wide), the clock the rows' own
    `timestamp` field uses, so a writer that stamps a row and picks its segment
    from ONE `now` keeps both on the same day.
    """
    day = day or _dt.datetime.now().date()
    return f"goal-duplication-overrides-{day.isoformat()}.jsonl"


def segment_path(world_dir, day=None):
    """Where the writer appends: `<world_dir>/telemetry/<segment_name(day)>`."""
    return _Path(world_dir) / SEGMENT_DIR / segment_name(day)


def ledger_paths(world_dir):
    """Every file holding audit rows, oldest first: the legacy file, then the
    segments in lexical (= chronological) order.

    A reader that concatenates these sees one history across the cutover with no
    special-casing. A missing legacy file or telemetry directory is not an
    error: a fresh world has neither.
    """
    base = _Path(world_dir)
    paths = []
    legacy = base / LEGACY_NAME
    if legacy.is_file():
        paths.append(legacy)
    seg_dir = base / SEGMENT_DIR
    if seg_dir.is_dir():
        for seg in sorted(seg_dir.glob("goal-duplication-overrides-*.jsonl")):
            if _SEGMENT_RE.match(seg.name) and seg.is_file():
                paths.append(seg)
    return paths
