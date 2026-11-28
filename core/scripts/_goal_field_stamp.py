"""_goal_field_stamp.py - per-field amendment stamps of a goal record ().

WHY THIS EXISTS. Some goal writers change one field and leave last_modified alone:
the cascade that drops a finished goal from its dependents' blocked_by is the
measured one (g-384-27: removed at 16:12:06Z, put back by a merge 161.5 s later).
The goal merge (coordination_merge._merge_goal) picks a whole-record base by
last_modified and, on a tie, by the canonical JSON of the record, so such an
amendment survives only when its copy happens to be picked. The merge therefore
orders each STAMPED field by a stamp the writer wrote in the same mutation: the
copy with the strictly later stamp decides that field, absence included.

THE WRITERS' CONTRACT (guard-2872, guard-1153; a merge tier with no writer leaves
the bug live, rb-5493). Every writer of a stamped field:
  1. takes snapshot(goal) BEFORE it mutates the goal;
  2. calls stamp_changes(goal, before, now) AFTER its last mutation of that goal,
     inside the same locked write, so the field and its stamp persist together;
  3. passes `now` as that write's own moment, in the writers' last_modified shape
     (datetime.now().isoformat(timespec="seconds")).
Only a field whose value CHANGED is stamped: a write that leaves the value as it
was must not outrank a peer's real change, and an absent key reads as None. The
stamp is strictly newer than the stamp this copy already holds for the field, so a
writer that has seen a stamp always writes a later one, even within the same second
or on a box whose clock runs behind. Nothing clears a stamp.

An UNSTAMPED later write loses to an EARLIER stamped one, so EVERY writer of a
stamped field stamps, the direct field writers included. The writers are listed in
goal-schemas.md; test_goal_field_stamp_writers.py fails the day a new one is not.

Shared by the daemon (mind_api/src/endpoints/aspirations_write.py), the CLI
(core/scripts/aspirations.py), _decomposed_dependents and coordination_merge
(guard-742: one definition, no twin). Stdlib only and no clock, because
coordination_merge imports this at module level and the version-control merge
driver loads coordination_merge: a framework copy that takes coordination_merge.py
must take this file with it.
"""

from __future__ import annotations

import copy
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

MAP_FIELD = "amended_fields"

# The goal fields the merge orders by stamp. A field joins this tuple only together
# with EVERY writer of it stamping in the same mutation (rb-5493).
STAMPED_FIELDS = ("blocked_by", "blocked_since")

# The writers' last_modified shape: datetime.now().isoformat(timespec="seconds").
_FORMAT = "%Y-%m-%dT%H:%M:%S"
_SHAPE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")
_ABSENT = object()


def _well_formed(value: Any) -> Optional[str]:
    if not isinstance(value, str) or not _SHAPE.fullmatch(value):
        return None
    try:
        datetime.strptime(value, _FORMAT)
    except ValueError:
        return None
    return value


def read(goal: Any, field: str) -> Optional[str]:
    """The goal's stamp for `field` when it is a well-formed time, else None.

    Absent and malformed read alike, so a damaged value can never outrank a real
    stamp in the merge's comparison.
    """
    stamps = goal.get(MAP_FIELD) if isinstance(goal, dict) else None
    if not isinstance(stamps, dict):
        return None
    return _well_formed(stamps.get(field))


def next_stamp(prev: Any, now: str) -> str:
    """The stamp for a change written at `now`, given the stamp the copy holds.

    `now`, unless `prev` is a well-formed stamp that is not older; then one second
    past `prev`. Raises ValueError when `now` is not a well-formed time: a writer
    that cannot name its own moment must fail, not stamp garbage.
    """
    if _well_formed(now) is None:
        raise ValueError(f"now must be YYYY-MM-DDTHH:MM:SS, got {now!r}")
    prev = _well_formed(prev)
    if prev is None or now > prev:
        return now
    return (datetime.strptime(prev, _FORMAT) + timedelta(seconds=1)).strftime(_FORMAT)


def snapshot(goal: Dict[str, Any]) -> Dict[str, Any]:
    """The stamped fields as the goal holds them now, for stamp_changes to compare."""
    return {f: (copy.deepcopy(goal[f]) if f in goal else _ABSENT)
            for f in STAMPED_FIELDS}


def stamp_changes(goal: Dict[str, Any], before: Dict[str, Any], now: str) -> List[str]:
    """Stamp each stamped field whose value differs from `before`; return those fields.

    `before` is snapshot(goal) taken before the writer's mutation. Unchanged fields
    get no stamp, and a goal none of them changed on is left byte-identical (no map
    key is added). The map is rewritten with sorted keys.
    """
    changed = [f for f in STAMPED_FIELDS
               if (None if before.get(f, _ABSENT) is _ABSENT else before[f]) != goal.get(f)]
    if not changed:
        return []
    held = goal.get(MAP_FIELD)
    stamps = dict(held) if isinstance(held, dict) else {}
    for f in changed:
        stamps[f] = next_stamp(stamps.get(f), now)
    goal[MAP_FIELD] = {k: stamps[k] for k in sorted(stamps)}
    return changed
