"""Net backoff: a time safety net may not re-offer a goal sooner than its hand-back history earns ().

THE DEFECT. A stored wait that opens on a TIME is a clock the selector re-offers on: a Body
stores a `--safety-after <ts>` inside a command_succeeds probe — a Body-chosen time at which
the probe exits 0 whatever the world did — or an after_time wait that is nothing but a clock,
and the goal comes back the moment that time passes, whether or not the real gate opened. The
selector's own 12 h not-due hold does not bound it: wait_anchors (reducer_selection_policy)
reads after_time.anchor and `--after`, NOT `--safety-after`, so any wait anchored at or after
the release LIFTS the hold. Measured 2026-12-16 over the open queue: 109 goals handed back
not-due 3+ times, 42 of them holding a command_succeeds wait with `--safety-after`; the
selector re-offered, a Body claimed, found the gate shut, and handed it back again. Median
14.9 h between consecutive hand-backs. Lengthening the hold alone changes nothing for these
goals (the anchor lifts it), so the net itself has to be the thing that is bounded.

THE LADDER (required_net_hours). The more often a goal has been handed back not-due without
moving, the longer the next net must wait, and a hand-back that carries progress resets the
count (the goal moved, the loop broke):
    0-2 not-due hand-backs since the last progress entry  ->  24 h
    3-4                                                     ->  48 h
    5 or more                                              ->  96 h
The floor is measured from the NEWEST not-due hand-back since that progress entry: the net a
wait may carry must be at or after (newest not-due release) + required_net_hours.

WHAT COUNTS AS A NET (net_times). The times a wait opens on, which are the only times the
selector can re-offer on a clock:
  * every `--safety-after <ISO>` inside a command_succeeds command — the Body-chosen time the
    probe exits 0 at;
  * an after_time wait's available_at (anchor + delay_seconds) — an after_time with no real
    event behind it IS a clock;
A `--after` anchor is NOT a net here: it is the event's own time (g-378-17382 reads it to
LIFT the hold on purpose), and a wait keyed on a real event opens when the event lands. An
entry that carries no net time is never refused: a PR-merge gate, a reply-wait, a script
probe — nothing to bound.

SCOPE. A recurring goal's interval IS its gate (reducer_selection_policy exempts it from the
12 h hold), so `recurring=True` is exempt (decision_path "recurring-exempt"); the writer and
the daemon pass the goal's own flag. A real event inside the backoff still opens the goal:
this module bounds only the NET, never the event. The selector's hold, the defer clock and
every release kind keep working exactly as before — the only new refusal is a stored wait
whose earliest clock-opens-before is earlier than the ladder allows.

Pure: no I/O, no clock read, no config read. A caller hands in the release_negatives list
(the goal's own rows) and, per entry, the entry itself. No try/except anywhere (guard-3803):
a handler that wraps a deny message turns a bug in composing it into an approval. Callers
wrap the CALL, never the composition.

Public API:
    SAFETY_AFTER_FLAG     -- the --safety-after pattern (module-level, tests pin it)
    net_times(entry) -> [(label, naive datetime)]
    required_net_hours(release_negatives) -> float
    last_not_due_release_at(release_negatives) -> naive datetime | None
    net_after_release(release_negatives, at) -> naive datetime
    evaluate_net_backoff(entry, release_negatives, *, recurring=False, goal_id=None) -> dict
"""
from __future__ import annotations

import datetime
import re
from typing import Any, Dict, List, Optional, Tuple

#: The Body-chosen time a command_succeeds probe exits 0 at: `--safety-after <ISO>` or
#: `--safety-after=<ISO>`. Same timestamp shape as the selector's _AFTER_FLAG ():
#: minute precision or better.
SAFETY_AFTER_FLAG = re.compile(
    r"--safety-after[=\s]+['\"]?(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?)")

#: The ladder, newest-not-due-release + hours -> minimum net time.
LADDER: Tuple[Tuple[int, float], ...] = ((5, 96.0), (3, 48.0), (0, 24.0))

#: Release rows that reset the count: a hand-back that carried progress moved the goal.
PROGRESS_KIND = "progress"
NOT_DUE_KIND = "not-due"


def parse_ts(value: Any) -> Optional[datetime.datetime]:
    """A naive datetime from the first 19 chars of an ISO string, else None (stored_waits.parse_ts)."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.datetime.fromisoformat(value.strip()[:19])
    except ValueError:
        return None


def net_times(entry: Any) -> List[Tuple[str, datetime.datetime]]:
    """The clock times this entry opens on, as (label, naive datetime) pairs, in entry order.

    command_succeeds: every `--safety-after <ISO>` in the command. after_time: one pair, the
    available_at = anchor + delay_seconds, labelled "available_at". An entry that is not a
    dict, or carries no clock, yields []. An anchor or flag that does not parse is skipped,
    never guessed (the writer's own evaluation refuses an unevaluable entry; this gate is not
    where that is decided)."""
    if not isinstance(entry, dict):
        return []
    ptype = entry.get("type")
    out: List[Tuple[str, datetime.datetime]] = []
    if ptype == "command_succeeds":
        for m in SAFETY_AFTER_FLAG.finditer(str(entry.get("command") or "")):
            ts = parse_ts(m.group(1))
            if ts is not None:
                out.append(("safety_after", ts))
    elif ptype == "after_time":
        anchor = parse_ts(entry.get("anchor"))
        delay = entry.get("delay_seconds")
        if anchor is not None and isinstance(delay, (int, float)) and not isinstance(delay, bool) \
                and delay >= 0:
            out.append(("available_at", anchor + datetime.timedelta(seconds=float(delay))))
    return out


def _rows(release_negatives: Any) -> List[dict]:
    return [e for e in (release_negatives if isinstance(release_negatives, list) else [])
            if isinstance(e, dict)]


def _count_since_progress(release_negatives: Any) -> "tuple[int, Optional[datetime.datetime]]":
    """(not-due hand-backs after the newest progress entry, that newest progress time or None).

    A not-due row whose `at` does not parse is skipped, never counted (guard-487: an undated
    row cannot bound a window, and a hold it invented would hold the goal for good)."""
    newest_progress: Optional[datetime.datetime] = None
    for e in _rows(release_negatives):
        kind = str(e.get("kind") or "").strip().lower()
        if kind == PROGRESS_KIND:
            ts = parse_ts(e.get("at"))
            if ts is not None and (newest_progress is None or ts > newest_progress):
                newest_progress = ts
    count = 0
    for e in _rows(release_negatives):
        kind = str(e.get("kind") or "").strip().lower()
        if kind != NOT_DUE_KIND:
            continue
        ts = parse_ts(e.get("at"))
        if ts is None:
            continue
        if newest_progress is not None and ts < newest_progress:
            continue
        count += 1
    return count, newest_progress


def required_net_hours(release_negatives: Any) -> float:
    """The ladder hour count for this goal's not-due hand-back history: 24 / 48 / 96.

    0-2 hand-backs since the last progress entry -> 24.0; 3-4 -> 48.0; 5 or more -> 96.0.
    A progress hand-back resets the count to the not-due rows after it. A malformed history
    reads as 0 (the floor), never as an error: the ladder bounds nets, and the floor is the
    least this goal has earned."""
    count, _ = _count_since_progress(release_negatives)
    for threshold, hours in LADDER:
        if count >= threshold:
            return hours
    return 24.0


def last_not_due_release_at(release_negatives: Any) -> Optional[datetime.datetime]:
    """The newest dated not-due hand-back at or after the newest progress entry, else None.

    None means there is no hand-back for the net to be measured from (no not-due rows, or all
    of them predate the progress reset or do not parse), and there is then no bound: the
    ladder measures from the LAST hand-back, and there is none."""
    _, newest_progress = _count_since_progress(release_negatives)
    newest: Optional[datetime.datetime] = None
    for e in _rows(release_negatives):
        if str(e.get("kind") or "").strip().lower() != NOT_DUE_KIND:
            continue
        ts = parse_ts(e.get("at"))
        if ts is None:
            continue
        if newest_progress is not None and ts < newest_progress:
            continue
        if newest is None or ts > newest:
            newest = ts
    return newest


def net_after_release(release_negatives: Any, at: datetime.datetime) -> datetime.datetime:
    """The net a wait stored together with a not-due release made at `at` may carry ().

    The writer measures the backoff from that release, so it counts here as one more hand-back;
    the extra hour covers the minutes until it lands. None (a history nobody could read) takes
    the ladder's longest step, which no history exceeds."""
    if release_negatives is None:
        hours = max(step for _count, step in LADDER)
    else:
        this = {"kind": NOT_DUE_KIND, "at": at.isoformat(timespec="seconds")}
        hours = required_net_hours([*_rows(release_negatives), this])
    return at + datetime.timedelta(hours=hours + 1)


def evaluate_net_backoff(entry: Any, release_negatives: Any, *,
                         recurring: bool = False, goal_id: Optional[str] = None) -> Dict[str, Any]:
    """Decide whether this stored wait's earliest clock is inside the goal's net backoff.

    Refuses only when the entry carries at least one net time AND that time is earlier than
    (newest not-due release) + required_net_hours(release_negatives). Every branch sets
    decision_path (guard-502):
      "recurring-exempt"  — the goal's interval is its gate (g-378-18928 scope).
      "no-net"            — the entry opens on no clock time; nothing to bound.
      "no-history"        — the goal has no not-due hand-back to measure from.
      "within-backoff"    — the earliest clock is at or after the ladder's minimum.
      "inside-backoff"    — refusal: the earliest clock is inside the backoff.
    The message is built by CONCATENATION (guard-3803) and names the entry id, the offending
    time, the minimum, and the override."""
    result: Dict[str, Any] = {"refuse": False, "message": None, "required_hours": None,
                              "count": None, "earliest_net": None, "minimum_net": None,
                              "decision_path": "no-net"}
    if recurring:
        result["decision_path"] = "recurring-exempt"
        return result
    nets = net_times(entry)
    if not nets:
        return result
    count, _ = _count_since_progress(release_negatives)
    last = last_not_due_release_at(release_negatives)
    hours = required_net_hours(release_negatives)
    result["count"] = count
    result["required_hours"] = hours
    earliest_label, earliest = min(nets, key=lambda pair: pair[1])
    result["earliest_net"] = earliest.isoformat(timespec="seconds")
    result["earliest_net_label"] = earliest_label
    if last is None:
        result["decision_path"] = "no-history"
        return result
    minimum = last + datetime.timedelta(hours=hours)
    result["minimum_net"] = minimum.isoformat(timespec="seconds")
    if earliest >= minimum:
        result["decision_path"] = "within-backoff"
        return result
    where = str(goal_id) if goal_id else "<goal-id>"
    entry_id = entry.get("id") if isinstance(entry, dict) else None
    name = str(entry_id) if isinstance(entry_id, str) and entry_id.strip() else "(unnamed entry)"
    result["refuse"] = True
    result["decision_path"] = "inside-backoff"
    result["message"] = (
        "net_backoff: " + where + " has been handed back not-due " + str(count) + " time"
        + ("" if count == 1 else "s") + " since its last progress entry, so a stored wait may not "
        + "open on a time earlier than " + minimum.isoformat(timespec="seconds") + " (the newest "
        + "not-due hand-back at " + last.isoformat(timespec="seconds") + " + the " + _fmt_hours(hours)
        + " the ladder requires for " + str(count) + " hand-backs). The entry " + name
        + " opens on " + earliest_label + " " + earliest.isoformat(timespec="seconds")
        + ", inside that backoff: a goal whose only hold is a clock re-offers on the clock, not "
        + "on the event (g-378-18928). NOTHING WAS WRITTEN. Key the wait on where the answer "
        + "lands (a reply, a review at the head, a merge), or set the net at or after "
        + minimum.isoformat(timespec="seconds") + ", or pass --override-net-backoff \"<why this "
        + "clock is the real gate>\".")
    return result


def _fmt_hours(hours: float) -> str:
    return ("%g" % hours) + " h"