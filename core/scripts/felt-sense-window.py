#!/usr/bin/env python3
"""Count the felt-sense window before Lane 7 narrates a trend.

/felt-sense-checkin Phase 7 tells the model, before it asserts a trend about
its own behaviour ("drifting", "N consecutive X"), to read the working-memory
list `goals_completed_this_session`, keep the rows whose `_item_ts` is after
the last felt-sense stamp, and tally them by aspiration. That is a filter and
a count. This script does it and prints the split beside the run at the tail
of the window, because the trap the phase names is a perceived run (the last
few closes) read as the whole window. The model keeps the judgement of what
the counts mean, and the directive-lane metric stays with its own instrument.

Sources, both read-only:
  - `goals_completed_this_session`, the TOP-LEVEL slot: a list of rows
    {goal_id, aspiration_id, recurring, work_class, _item_ts}, one per close.
    NOT `loop_state.counted_goals_this_session` (distinct goals only, so a
    recurring goal's second close is missing) and NOT
    `loop_state.goals_completed_this_session` (an int counter).
  - `last_felt_sense_checkin`, the slot fresh-eyes-record-tick.sh writes:
    {timestamp, goals_count_at_last_fire}. A legacy bare-string stamp is read
    as the timestamp. With no readable stamp the window is the whole list.

The list resets each session, so when the stamp is older than the oldest row
the window is cut at the session start; the output says so, because the count
then covers less than the time since the last sweep. A row with no readable
`_item_ts` is left out and counted. A read that fails exits 2 and says which
slot, so an unreadable list never prints as an empty window. Otherwise exit 0.

Usage: felt-sense-window.sh [--json]
"""

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

LIST_SLOT = "goals_completed_this_session"
STAMP_SLOT = "last_felt_sense_checkin"
NONE_KEY = "(none)"


class ReadError(Exception):
    pass


def parse_stamp(value):
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.astimezone(timezone.utc)


def stamp_of(slot):
    """The last sweep's time from the stamp slot, in any shape it has held."""
    if isinstance(slot, dict):
        return slot.get("timestamp")
    if isinstance(slot, str):
        return slot
    return None


def tail_run(keys):
    """(key, length) of the run of equal keys at the end of the list."""
    if not keys:
        return None, 0
    last = keys[-1]
    n = 0
    for k in reversed(keys):
        if k != last:
            break
        n += 1
    return last, n


def longest_run(keys):
    best_key, best = None, 0
    cur_key, cur = None, 0
    for k in keys:
        cur = cur + 1 if k == cur_key else 1
        cur_key = k
        if cur > best:
            best_key, best = k, cur
    return best_key, best


def share(counter, total):
    return [{"key": k, "closes": n, "share": round(n / total, 3) if total else 0.0}
            for k, n in sorted(counter.items(), key=lambda kv: (-kv[1], str(kv[0])))]


def window(rows, stamp_slot):
    since_raw = stamp_of(stamp_slot)
    since = parse_stamp(since_raw)
    dated, undated = [], 0
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            undated += 1
            continue
        ts = parse_stamp(row.get("_item_ts"))
        if ts is None:
            undated += 1
            continue
        dated.append((ts, row))
    dated.sort(key=lambda pair: pair[0])
    oldest = dated[0][0] if dated else None
    kept = [row for ts, row in dated if since is None or ts > since]
    asp_keys = [row.get("aspiration_id") or NONE_KEY for row in kept]
    total = len(kept)
    tail_key, tail_n = tail_run(asp_keys)
    long_key, long_n = longest_run(asp_keys)
    truncated = bool(since is not None and oldest is not None and since < oldest)
    return {
        "since": since_raw if since is not None else None,
        "stamp_unreadable": bool(since_raw) and since is None,
        "session_rows": len(dated) + undated,
        "rows_without_timestamp": undated,
        "closes": total,
        "distinct_goals": len({row.get("goal_id") for row in kept}),
        "recurring_closes": sum(1 for row in kept if row.get("recurring") is True),
        "by_aspiration": share(Counter(asp_keys), total),
        "by_work_class": share(Counter(row.get("work_class") or NONE_KEY for row in kept), total),
        "tail_run": {"aspiration_id": tail_key, "closes": tail_n},
        "longest_run": {"aspiration_id": long_key, "closes": long_n},
        "cut_at_session_start": truncated,
        "oldest_row": oldest.strftime("%Y-%m-%dT%H:%M:%S") if oldest else None,
    }


def read_slot(slot, reader=None):
    if reader is None:
        import _rt

        def reader(name):
            try:
                return _rt.wm_read(slot=name, as_json=True)
            except _rt.RtError as exc:
                raise ReadError(f"{name}: {exc}")
    raw = (reader(slot) or "").strip()
    if not raw or raw == "null":
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        raise ReadError(f"{slot}: not JSON ({len(raw.encode('utf-8'))} bytes)")


def render_text(w):
    def top(items, n=5):
        return ", ".join(f"{i['key']} {i['closes']} ({i['share']:.0%})" for i in items[:n]) or "none"
    lines = [f"Felt-sense window: {w['closes']} closes since {w['since'] or 'the session start (no stamp)'}"
             f" ({w['distinct_goals']} distinct goals, {w['recurring_closes']} recurring closes)"]
    lines.append(f"  by aspiration: {top(w['by_aspiration'])}")
    lines.append(f"  by work_class: {top(w['by_work_class'])}")
    t, lr = w["tail_run"], w["longest_run"]
    lines.append(f"  run at the tail: {t['closes']} x {t['aspiration_id']}; "
                 f"longest run: {lr['closes']} x {lr['aspiration_id']}")
    if w["cut_at_session_start"]:
        lines.append(f"  note: the stamp predates this session's list (oldest row {w['oldest_row']}), "
                     "so the window covers less than the time since the last sweep")
    if w["stamp_unreadable"]:
        lines.append("  note: the stamp could not be read, so the window is the whole list")
    if w["rows_without_timestamp"]:
        lines.append(f"  note: {w['rows_without_timestamp']} rows had no readable _item_ts and are left out")
    return "\n".join(lines)


def main(argv=None, reader=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        rows = read_slot(LIST_SLOT, reader)
        stamp = read_slot(STAMP_SLOT, reader)
    except ReadError as exc:
        print(f"felt-sense-window: could not read {exc}", file=sys.stderr)
        return 2
    if rows is not None and not isinstance(rows, list):
        print(f"felt-sense-window: {LIST_SLOT} is a {type(rows).__name__}, not a list", file=sys.stderr)
        return 2
    result = window(rows or [], stamp)
    print(json.dumps(result, indent=2, sort_keys=True) if args.json else render_text(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
