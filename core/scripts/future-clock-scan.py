#!/usr/bin/env python3
"""future-clock-scan.py -- flag a clock time typed into a durable row that is later than the row's own timestamp ().

A clock time typed from estimate instead of `date -u` was recorded as a lesson six times (guard-7669, guard-7762,
guard-6602, ...) without reaching the moment of writing. This is the detective pass over append-only rows that carry
their own timestamp: it compares the newest clock token in the text with the row timestamp.

A token flags when ALL hold: it is HH:MM[:SS] with no date qualifier on a different day, it falls more than SLACK_S and
at most MAX_AHEAD_S after the row timestamp (counting forward across midnight), and no deadline word sits in the
DEADLINE_WINDOW characters before it.

Feed it a store's wrapper output (e.g. `execution-diary.sh read --limit 100000 --json > rows.json`), never the raw store.
The row timestamp must be when the text was typed: a field copied from an older record is not evidence (g-115-15432).
Usage: future-clock-scan.py --replay <rows.json|rows.jsonl> [--days 7] [--ts-field timestamp] [--text-field content] [--show N]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

SLACK_S = 60
# A time typed from estimate sits minutes ahead (1 to 24 in the recorded incidents). A token further ahead is a
# schedule, or last night's time cited just after midnight: not this detector's finding.
MAX_AHEAD_S = 7200
DEADLINE_WINDOW = 40
# Words that mark the time after them as a stated schedule, matched as substrings of the lowercased window. The leading
# space or bracket keeps a word from matching inside a longer one (unplanned, extends by, unexpected). Add a word only
# after a replay in which every row it removes is a stated schedule (). Nothing re-checks a time a word hides:
# a typed time written just after one of these words is not found again except by such a replay.
DEADLINE_WORDS = ("resolves_by", "deadline", "until", "due", "slot", "window", "next", "fires",
                  " planned", " ends by", " expected", "(expected", "armed to")
_TOKEN = re.compile(r"(?<![\d:.\-T])(\d{1,2}):(\d{2})(?::(\d{2}))?(?![\d:])")
_DATE_BEFORE = re.compile(r"(?:\d{4}-)?(\d{2})-(\d{2})[T ]$")


def _parse_ts(ts: str) -> datetime | None:
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "")[:19])
    except ValueError:
        return None


def future_clock_hits(text: str, ts: datetime, slack_s: int = SLACK_S) -> list[tuple[int, str]]:
    """(offset, token) for each clock token in text more than slack and at most MAX_AHEAD_S after ts, counting forward
    across midnight, outside a deadline phrase."""
    out = []
    for m in _TOKEN.finditer(text):
        h, mi, s = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
        if h > 23 or mi > 59 or s > 59:
            continue
        before = text[max(0, m.start() - DEADLINE_WINDOW):m.start()]
        if any(w in before.lower() for w in DEADLINE_WORDS):
            continue
        d = _DATE_BEFORE.search(text[max(0, m.start() - 12):m.start()])
        if d and (int(d.group(1)), int(d.group(2))) != (ts.month, ts.day):
            continue
        ahead = (ts.replace(hour=h, minute=mi, second=s, microsecond=0) - ts).total_seconds() % 86400
        if slack_s < ahead <= MAX_AHEAD_S:
            out.append((m.start(), m.group(0)))
    return out


def future_clock_tokens(text: str, ts: datetime, slack_s: int = SLACK_S) -> list[str]:
    return [tok for _, tok in future_clock_hits(text, ts, slack_s)]


def _load_rows(path: Path):
    """Rows from a JSON array (a store wrapper's --json output) or from JSONL."""
    text = path.read_text(encoding="utf-8", errors="replace")
    if text.lstrip().startswith("["):
        data = json.loads(text)
        return [r for r in data if isinstance(r, dict)]
    rows = []
    for line in text.splitlines():
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(r, dict):
            rows.append(r)
    return rows


def replay(path: Path, days: int, ts_field: str, text_field: str, now: datetime | None = None):
    return scan_rows(_load_rows(path), days, ts_field, text_field, now)


def scan_rows(rows, days: float, ts_field: str, text_field: str, now: datetime | None = None):
    """(rows scanned, rows flagged, hits) over rows already parsed: the call a cadence pass makes ()."""
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    total = flagged = 0
    hits = []
    for row in rows:
        ts = _parse_ts(row.get(ts_field, ""))
        if ts is None or now - ts > timedelta(days=days):
            continue
        total += 1
        text = str(row.get(text_field, ""))
        found = future_clock_hits(text, ts)
        if found:
            flagged += 1
            at = found[0][0]
            hits.append({"ts": row.get(ts_field), "tokens": [t for _, t in found], "goal_id": row.get("goal_id"),
                         "context": text[max(0, at - 70):at + 70].replace("\n", " ")})
    return total, flagged, hits


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--replay", required=True)
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--ts-field", default="timestamp")
    ap.add_argument("--text-field", default="content")
    ap.add_argument("--show", type=int, default=5)
    a = ap.parse_args(argv)
    p = Path(a.replay)
    if not p.is_file():
        print(f"future-clock-scan: no such file: {p}", file=sys.stderr)
        return 2
    total, flagged, hits = replay(p, a.days, a.ts_field, a.text_field)
    print(json.dumps({"file": p.name, "days": a.days, "rows_scanned": total, "rows_flagged": flagged,
                      "bytes": p.stat().st_size}))
    for h in hits[: a.show]:
        print(f"  {h['ts']} {h['tokens']} {h['context']}")
    return 0 if total else 3


if __name__ == "__main__":
    sys.exit(main())
