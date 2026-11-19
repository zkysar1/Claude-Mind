"""_reopen_stamp.py - the reopen stamp of a goal that is not recurring ().

A write that moves such a goal OUT of a terminal status (the writers' set:
completed, skipped, expired, decomposed, superseded) is a deliberate reopen.
The goal merge (coordination_merge._merge_goal) lets a status in its own
terminal set (completed, skipped, expired) dominate a non-terminal one, so that
a copy which never saw a completion cannot revert it (the 2026-07-03 clobber).
On its own that rule cannot tell such a copy from a reopen made AFTER the
completion, and it put the terminal status back over three measured reopens
(g-115-15270).

The writers stamp the reopen in FIELD and never clear it:
  - aspirations.py cmd_update_goal, and its daemon twin
    mind_api/src/endpoints/aspirations_write.py update_goal (guard-742: both
    write paths must behave identically, hence one definition here).
The merge reads it: when two copies carry different stamps, the copy with the
newer stamp decides the merged status. Only a writer that SAW a terminal status
writes a stamp, so a newer stamp says its copy saw everything the older epoch
held. A re-close keeps the stamp and stays in the same epoch, where the merge's
terminal-dominates rule protects a re-close to completed, skipped or expired;
decomposed and superseded are outside that rule's set.

Stdlib only, because coordination_merge imports this at module level and the
version-control merge driver loads coordination_merge: a framework copy that
takes coordination_merge.py must take this file with it.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Optional

FIELD = "reopened_at"

# The writers' last_modified shape: datetime.now().isoformat(timespec="seconds").
_FORMAT = "%Y-%m-%dT%H:%M:%S"
_SHAPE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")


def read(goal) -> Optional[str]:
    """The goal's stamp when it is a well-formed time, else None.

    Absent and malformed read alike, so a damaged value can never outrank a
    real stamp in the merge's comparison.
    """
    value = goal.get(FIELD) if isinstance(goal, dict) else None
    if not isinstance(value, str) or not _SHAPE.fullmatch(value):
        return None
    try:
        datetime.strptime(value, _FORMAT)
    except ValueError:
        return None
    return value


def next_stamp(goal, now: str) -> str:
    """The stamp for a reopen written at `now` (that write's last_modified).

    `now`, unless the goal already holds a stamp that is not older; then one
    second past that stamp. So a writer that has seen a stamp always writes a
    strictly newer one, even within the same second or on a box whose clock
    runs behind the box that wrote the stored stamp.
    """
    prev = read(goal)
    if prev is None or now > prev:
        return now
    return (datetime.strptime(prev, _FORMAT) + timedelta(seconds=1)).strftime(_FORMAT)
