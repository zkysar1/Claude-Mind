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

THE OTHER HALF (g-353-13847): A WAIT WITH NO NET GETS A LAST MOMENT. "Nothing to bound" made the wait
with no end the easiest one to store, and nothing ever ended it. On 2026-12-26 open goals carried 75
of them, and important goals stood behind events nobody had been asked to make happen. So the same
ladder now also says when a wait ENDS:
  * time_limit: the `net_at` of a wait on an event, one step after it is stored or after the latest
    moment its own command names. goal-precondition-set.py stamps it on a wait it stores; the daemon
    stamps it on a wait a goal is filed with or a verification block is rewritten with
    (limit_new_waits). From then predicate.evaluate opens the wait and says that the event was not
    seen; predicate.unseen_events tells the agent that claims the goal, after looking once more.
  * renew_passed_limits: a not-due hand-back says that the event is still to come, so the daemon moves
    a limit that has passed one step on. The goal then comes back on the ladder, not at every look.
  * words_wait_ends_at: when a hold written in words alone (`precondition_unmet: ...`) stops hiding its
    goal. The selector asks it on both sides (collect_candidates and collect_blocked). A later moment
    the words name also ends the 12 h not-due hold (reducer_selection_policy), as deferred_until does.
A limit opens a goal, it proves nothing: whoever asks whether the event has happened asks the wait
without it (event_only). A guard that has to stay shut however long it takes says so itself:
`no_limit: "<why, and who ends it>"`.

SCOPE. A recurring goal's interval IS its gate (reducer_selection_policy exempts it from the
12 h hold), so `recurring=True` is exempt (decision_path "recurring-exempt"); the writer and
the daemon pass the goal's own flag. Its hold in words does end by the ladder: nothing else would
end it before the flat timeout. A real event inside the backoff still opens the goal:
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
    evaluate_net_backoff(entry, release_negatives, *, recurring=False, goal_id=None, held=None) -> dict
    NET_AT                -- the key a stored wait carries its time limit under
    clock_moments(command) -> list[naive datetime]
    event_only(wait) -> dict
    holds_already(stored, wait) -> bool
    is_pin(entry) -> bool
    time_limit(entry, release_negatives, at, *, recurring=False) -> str | None
    limit_new_waits(verification, at, *, stored=(), release_negatives=(), recurring=False) -> list[str]
    limit_note(stamped) -> str
    renew_passed_limits(verification, release_negatives, at) -> list[str]
    named_moments(reason) -> list[naive datetime]
    words_wait_ends_at(reason, set_at, release_negatives) -> naive datetime | None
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

#: The time limit of a wait on an event (), naive UTC like every timestamp in a goal record.
NET_AT = "net_at"

#: A guard that has to stay shut however long it takes: `no_limit: "<why, and who ends it>"`.
NO_LIMIT = "no_limit"

#: When somebody last said that the reason of such a guard still holds, by giving the same wait again.
CONFIRMED_AT = "confirmed_at"

#: What a writer adds to a wait, never part of what it waits for (goal-precondition-set.py same_wait).
_WRITER_MARKS = ("stored_at", "carried_at", "unmet_at_store", "held_since", NET_AT, CONFIRMED_AT)

#: The wait on another goal: predicate.py holds it past its limit for as long as that goal is open.
GOAL_WAIT = "goal_completed_after"

#: The two commands that ask about the box or the agent, not about an event.
_PIN_COMMAND = re.compile(r"\b(?:platform-check|curriculum-contract-check)\.sh\b")

#: A command that reads a clock (`$(date ...)`, a probe's own `--net`, a `..._NET=` variable), and how
#: the stored ones spell a moment: ISO, digits from the day down to the second, epoch seconds.
_READS_CLOCK = re.compile(r"\$\(\s*date\b|--net\b|\b\w*NET=")
_MOMENT = re.compile(r"(?<![\w-])(\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?)?"
                     r"|20\d{6}T\d{6}|20\d{6}(?:\d{2}){0,3}|1[6-9]\d{8})Z?(?![\w-])")
_DIGITS = {8: "%Y%m%d", 10: "%Y%m%d%H", 12: "%Y%m%d%H%M", 14: "%Y%m%d%H%M%S", 15: "%Y%m%dT%H%M%S"}

#: The prefix of a hold that waits for a condition, and a moment named in its words.
WORDS_WAIT_PREFIX = "precondition_unmet:"
_NAMED_MOMENT = re.compile(r"\b(?:net|by|until|not[ _-]before)[\s=:]+"
                           r"(\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?)?)", re.I)

#: A hold and the hand-back it was written with land within seconds of each other (at most 276 s over
#: the open goals of 2026-12-26).
_SAME_HAND_BACK = datetime.timedelta(minutes=10)


def parse_ts(value: Any) -> Optional[datetime.datetime]:
    """A naive UTC datetime from the first 19 chars of an ISO string, else None.

    A year outside 2000 to 8999 is a placeholder (a zero time, "never") and reads as None: every sum
    in this module then stays in range, and one bad record cannot end a selection or a write."""
    if not isinstance(value, str):
        return None
    try:
        ts = datetime.datetime.fromisoformat(value.strip()[:19])
    except ValueError:
        return None
    if not 2000 <= ts.year < 9000:
        return None
    return ts if ts.tzinfo is None else ts.astimezone(datetime.timezone.utc).replace(tzinfo=None)


def _moment(text: str) -> Optional[datetime.datetime]:
    if "-" in text:
        return parse_ts(text)
    if text[0] == "1":
        return datetime.datetime.fromtimestamp(int(text), datetime.timezone.utc).replace(tzinfo=None)
    try:
        return datetime.datetime.strptime(text, _DIGITS[len(text)])
    except ValueError:
        return None


def clock_moments(command: Any) -> List[datetime.datetime]:
    """The moments a command that reads a clock names, in order, else []."""
    text = str(command or "")
    if not _READS_CLOCK.search(text):
        return []
    return [t for t in map(_moment, _MOMENT.findall(text)) if t is not None]


def net_times(entry: Any) -> List[Tuple[str, datetime.datetime]]:
    """The clock times this entry opens on, as (label, naive datetime) pairs, in entry order.

    command_succeeds: every `--safety-after <ISO>` in the command. after_time: one pair, the
    available_at = anchor + delay_seconds, labelled "available_at". Any type: its `net_at`. An
    entry that is not a dict, or carries no clock, yields []. An anchor or flag that does not
    parse is skipped, never guessed (the writer's own evaluation refuses an unevaluable entry;
    this gate is not where that is decided)."""
    if not isinstance(entry, dict):
        return []
    ptype = entry.get("type")
    out: List[Tuple[str, datetime.datetime]] = []
    limit = parse_ts(entry.get(NET_AT))
    if limit is not None:
        out.append((NET_AT, limit))
    if ptype == "command_succeeds":
        for m in SAFETY_AFTER_FLAG.finditer(str(entry.get("command") or "")):
            ts = parse_ts(m.group(1))
            if ts is not None:
                out.append(("safety_after", ts))
    elif ptype == "after_time":
        anchor = parse_ts(entry.get("anchor"))
        delay = entry.get("delay_seconds")
        if anchor is not None and isinstance(delay, (int, float)) and not isinstance(delay, bool) \
                and 0 <= delay < 1e10:  # 317 years: no infinity, no sum past the last year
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


def event_only(wait: Dict[str, Any]) -> Dict[str, Any]:
    """The wait without its time limit: evaluated like this, it says whether the event has happened."""
    return {k: v for k, v in wait.items() if k != NET_AT}


def holds_already(stored: Any, wait: Dict[str, Any]) -> bool:
    """Does `stored` hold this wait, whatever marks it carries? The daemon sets the limit itself and the
    setter renews its stamps, so a block given back without a mark, or an old wait that gets one, brings
    no new wait."""
    return any(isinstance(s, dict) and _says(s) == _says(wait) for s in stored)


def _command(entry: Dict[str, Any]) -> str:
    return str(entry.get("command") or entry.get("cmd") or "")


def is_pin(entry: Dict[str, Any]) -> bool:
    """A wait on no event: a condition of the box or the agent, a note, or one the selector skips."""
    return bool(entry.get("box_local") is True or entry.get("selector_skip")
                or entry.get("type") in ("host_is", "not_machine_checkable")
                or _PIN_COMMAND.search(_command(entry)))


def waits_on_event(wait: Dict[str, Any]) -> bool:
    """Does this wait look for something to happen? A pin does not, and neither does a plain clock."""
    return wait.get("type") != "after_time" and not is_pin(wait)


def guard_reason(entry: Dict[str, Any]) -> str:
    """Why this wait has to stay shut past every limit, in its writer's words, else ""."""
    why = entry.get(NO_LIMIT)
    return why.strip() if isinstance(why, str) else ""


def time_limit(entry: Any, release_negatives: Any, at: datetime.datetime, *,
               recurring: bool = False) -> Optional[str]:
    """The `net_at` a wait carries when it is stored at `at`, or None when it needs none ().

    One the wait names itself stands while it is still ahead. Else it is one step of the ladder after
    `at`, or after the latest moment its command names when that is later: a clock in a command may be
    one of two conditions that both have to hold, so it is no end of the wait. None for a wait that
    ends by itself (net_times), for a pin, for a guard that says in `no_limit` why it has none, and for a
    recurring goal, whose interval is its gate."""
    if not isinstance(entry, dict) or not entry.get("type"):
        return None
    own = parse_ts(entry.get(NET_AT))
    if own is not None and own > at:
        return entry[NET_AT]
    if recurring or is_pin(entry) or guard_reason(entry) or net_times(event_only(entry)):
        return None
    limit = net_after_release(release_negatives, max([at, *clock_moments(_command(entry))])).isoformat()
    if parse_ts(limit) is None:  # the command names a year that means "never"
        limit = net_after_release(release_negatives, at).isoformat()
    return limit[:19]


def limit_new_waits(verification: Any, at: datetime.datetime, *, stored: Any = (),
                    release_negatives: Any = (), recurring: bool = False) -> List[str]:
    """Give each new wait of a verification block its `net_at` ().

    39 of the 75 waits with no end had never passed goal-precondition-set.py: a goal was filed with
    them, or its whole block was rewritten by hand. The daemon calls this on those paths (add-goal, a
    new aspiration, a `verification` write), not when an aspiration's `goals` are rewritten. A wait that
    says what one in `stored` says is not new: it keeps the limit it had, also when the caller left the
    key out, and one stored without a limit stays without. A `net_at` that has passed or cannot be read
    is no choice of a time and is replaced. A completion check loses the key: a check must never pass
    by waiting. Mutates the block and returns "<id> at <net_at>" per wait it gave a limit."""
    if not isinstance(verification, dict):
        return []
    checks, waits = verification.get("checks"), verification.get("preconditions")
    for check in checks if isinstance(checks, list) else []:
        if isinstance(check, dict):
            check.pop(NET_AT, None)
    known = [w for w in (stored if isinstance(stored, (list, tuple)) else ()) if isinstance(w, dict)]
    stamped = []
    for wait in waits if isinstance(waits, list) else []:
        if not isinstance(wait, dict):
            continue
        same = next((w for w in known if _says(w) == _says(wait)), None)
        had = same.get(NET_AT) if same else None
        given = wait.pop(NET_AT, None) or had
        if same is not None and given == had:
            limit = had
        else:
            limit = time_limit({**wait, NET_AT: given}, release_negatives or [], at, recurring=recurring)
        if limit:
            wait[NET_AT] = limit
            if limit != given and wait["type"] != GOAL_WAIT:  # that one holds while the other goal is open
                stamped.append(str(wait.get("id") or wait["type"]) + " at " + limit)
    return stamped


def _says(wait: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in wait.items() if k not in _WRITER_MARKS}


def limit_note(stamped: List[str]) -> str:
    """What the writer of a limited wait is told, one text for every path."""
    return ("time limit set on " + ", ".join(stamped) + ": from then on the wait no longer hides the goal, "
            "also when nobody has seen the event, because a wait whose event never comes hides its goal for "
            "good (g-353-13847). If an open goal makes it happen, wait on that goal instead "
            "(goal_completed_after or blocked_by). A condition of the box or the agent is no event: "
            "store it with box_local true. A guard that has to stay shut until somebody ends it carries "
            "no_limit \"<why, and who ends it>\".")


def renew_passed_limits(verification: Any, release_negatives: Any, at: datetime.datetime) -> List[str]:
    """Move each `net_at` that has passed at `at` one step of the ladder on ().

    For a not-due hand-back made at `at`, the newest row of `release_negatives`: a Body took the goal
    on its time limit, looked, and says that the event is still to come. Left as it was, the wait would
    stay open from here on. Mutates the waits and returns "<id> until <net_at>" per wait it moved."""
    waits = verification.get("preconditions") if isinstance(verification, dict) else None
    limit = (at + datetime.timedelta(hours=required_net_hours(release_negatives))).isoformat(timespec="seconds")
    moved = []
    for wait in waits if isinstance(waits, list) else []:
        passed = parse_ts(wait.get(NET_AT)) if isinstance(wait, dict) else None
        if passed is not None and passed <= at:
            wait[NET_AT] = limit
            moved.append(str(wait.get("id") or wait.get("type")) + " until " + limit)
    return moved


def named_moments(reason: Any) -> List[datetime.datetime]:
    """The moments a hold in words names (`net`, `by`, `until` or `not before` <moment>), else []."""
    text = str(reason or "").strip()
    if not text.lower().startswith(WORDS_WAIT_PREFIX):
        return []
    return [t for t in map(parse_ts, _NAMED_MOMENT.findall(text)) if t is not None]


def words_wait_ends_at(reason: Any, set_at: Any, release_negatives: Any) -> Optional[datetime.datetime]:
    """When a hold in words (`precondition_unmet: ...`) stops hiding its goal, else None ().

    Nothing re-reads such a hold, bar the few fixed forms defer-recheck.py knows: a sweep cannot evaluate
    a sentence. It starts at the newer of its own
    stamp and the newest not-due hand-back, and lasts the ladder's hours. A later moment its words name
    (named_moments) is the author's own choice of when to look again and replaces the ladder, held to
    the rule a stored clock is held to (evaluate_net_backoff): not inside the backoff of the hand-backs
    BEFORE the one this hold was written with. None for any other text, and for a hold with no readable
    stamp and no hand-back: the caller's own timeout decides."""
    if not str(reason or "").strip().lower().startswith(WORDS_WAIT_PREFIX):
        return None
    starts = [t for t in (parse_ts(set_at), last_not_due_release_at(release_negatives)) if t is not None]
    if not starts:
        return None
    start = max(starts)
    named = [t for t in named_moments(reason) if t > start]
    if not named:
        return start + datetime.timedelta(hours=required_net_hours(release_negatives))
    before = [e for e in _rows(release_negatives)
              if (parse_ts(e.get("at")) or start) < start - _SAME_HAND_BACK]
    last = last_not_due_release_at(before)
    floor = [] if last is None else [last + datetime.timedelta(hours=required_net_hours(before))]
    return max([max(named), *floor])


def evaluate_net_backoff(entry: Any, release_negatives: Any, *, recurring: bool = False,
                         goal_id: Optional[str] = None, held: Any = None) -> Dict[str, Any]:
    """Decide whether this stored wait's earliest clock is inside the goal's net backoff.

    Refuses only when the entry carries at least one net time AND that time is earlier than
    (newest not-due release) + required_net_hours(release_negatives). `held` is the wait the goal
    has under this id: a time limit it already carried is no net that this write brings. Every
    branch sets decision_path (guard-502):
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
    if isinstance(entry, dict) and isinstance(held, dict) and entry.get(NET_AT) == held.get(NET_AT):
        entry = event_only(entry)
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