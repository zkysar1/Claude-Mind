"""Replay-facing exclusion of capture entries a world has sealed ().

One generic mechanism, domain-free in core: the world declares, as DATA, the
goal ids whose capture-lane entries a replay must neither READ nor DRAIN.
Same existence-gated pattern as the sealed-surfaces gate (core ships the
mechanism, the world declares the values; a world that declares nothing gets
a mechanism that does nothing).

The declaration file: `$WORLD_PATH/conventions/replay-excluded-goal-ids.json`

    {"schema": 1,
     "goal_ids": ["g-..."],
     "note": "why these ids are here"}

Why a world-side list and not a goal-record flag: the consumer of the
exclusion is a REPLAY read of a capture slot, which never opens the goal
store; a list the reader can resolve from the world it already has is the
smaller coupling, and the list is editable by the same convention lane that
seals the surface in the first place.

Fail-open, like the sealed-surfaces gate: a missing or unparseable file means
"this world declares nothing" — the read answers unfiltered and the drain
subtracts everything the batch names. A declaration that fails to parse is
NAMED on stderr so the silence is never invisible.

Both consumers import from here and never inline the logic:
  - GET  /v1/wm/read   (endpoints/wm.py)     with exclude_replay=1
  - POST /v1/wm/drain-goals (endpoints/wm_write.py), always
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Set

RELATIVE_PATH = ("conventions", "replay-excluded-goal-ids.json")


def declaration_path(world_path: Path) -> Path:
    return Path(world_path).joinpath(*RELATIVE_PATH)


def excluded_goal_ids(world_path: Optional[Path]) -> Set[str]:
    """The goal ids this world seals from replay. Empty set = nothing sealed.

    Accepts the object form {"goal_ids": [...]} and a bare JSON list. A
    non-string element is skipped (a malformed row must not poison the whole
    declaration); a file that fails to parse entirely yields the empty set
    with a stderr warning.
    """
    if world_path is None:
        return set()
    path = declaration_path(world_path)
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return set()  # world declares nothing — inert, not an error
    try:
        doc: Any = json.loads(raw)
    except (json.JSONDecodeError, ValueError) as e:
        print(f"[replay_exclusion] WARN: {path} is not valid JSON ({e}); "
              f"treating as no declaration.", file=sys.stderr)
        return set()
    if isinstance(doc, list):
        ids = doc
    elif isinstance(doc, dict):
        ids = doc.get("goal_ids")
        if not isinstance(ids, list):
            print(f"[replay_exclusion] WARN: {path} has no 'goal_ids' list; "
                  f"treating as no declaration.", file=sys.stderr)
            return set()
    else:
        print(f"[replay_exclusion] WARN: {path} is neither an object nor a "
              f"list; treating as no declaration.", file=sys.stderr)
        return set()
    return {g for g in ids if isinstance(g, str) and g.strip()}


def entry_goal_id(entry: Any) -> Optional[str]:
    """The goal an entry belongs to: `goal_id` wins, `goal` is the alias.

    Lock-step with the drain matcher in endpoints/wm_write.py::drain_goals
    (g-115-10348) — the read filter and the drain must classify an entry the
    same way, or an entry the read lets through could be subtracted unread.
    Non-dict entries belong to no goal.
    """
    if not isinstance(entry, dict):
        return None
    gid = entry.get("goal_id") or entry.get("goal")
    if isinstance(gid, str) and gid.strip():
        return gid.strip()
    return None


def filter_excluded(entries: Iterable[Any], excluded: Set[str]) -> list:
    """Entries whose goal is NOT in `excluded`, in order.

    An entry with no resolvable goal id is KEPT: the exclusion is a goal-keyed
    predicate, and an entry the classifier cannot classify must not be
    destroyed by it (same rule as the drain's own keeper).
    """
    if not excluded:
        return list(entries)
    return [e for e in entries if entry_goal_id(e) not in excluded]
