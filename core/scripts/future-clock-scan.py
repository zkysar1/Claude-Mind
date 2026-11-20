#!/usr/bin/env python3
"""future-clock-scan.py -- flag a clock time typed into a durable row that is later than the row's own timestamp ().

A clock time typed from estimate instead of `date -u` was recorded as a lesson six times (guard-7669, guard-7762,
guard-6602, ...) without reaching the moment of writing. This is the detective pass over append-only rows that carry
their own timestamp: it compares the newest clock token in the text with the row timestamp.

A token flags when ALL hold: it is HH:MM[:SS] with no date qualifier on a different day, it is later than the row
timestamp plus SLACK_S, and no deadline word sits in the DEADLINE_WINDOW characters before it.

Feed it a store's wrapper output (e.g. `execution-diary.sh read --limit 100000 --json > rows.json`), never the raw store.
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
DEADLINE_WINDOW = 40
DEADLINE_WORDS = ("resolves_by", "deadline", "until", "due", "slot", "window", "next", "fires")
_TOKEN = re.compile(r"(?<![\d:.\-T])(\d{1,2}):(\d{2})(?::(\d{2}))?(?![\d:])")
_DATE_BEFORE = re.compile(r"(?:\d{4}-)?(\d{2})-(\d{2})[T ]$")


def _parse_ts(ts: str) -> datetime | None:
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "")[:19])
    except ValueError:
        return None


def future_clock_tokens(text: str, ts: datetime, slack_s: int = SLACK_S) -> list[str]:
    """Clock tokens in text that read later than ts + slack on ts's own day, outside a deadline phrase."""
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
        tok = ts.replace(hour=h, minute=mi, second=s, microsecond=0)
        if tok - ts > timedelta(seconds=slack_s):
            out.append(m.group(0))
    return out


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
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    total = flagged = 0
    hits = []
    for row in _load_rows(path):
        ts = _parse_ts(row.get(ts_field, ""))
        if ts is None or now - ts > timedelta(days=days):
            continue
        total += 1
        toks = future_clock_tokens(str(row.get(text_field, "")), ts)
        if toks:
            flagged += 1
            hits.append((row.get(ts_field), toks, str(row.get(text_field, ""))[:140]))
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
    for ts, toks, txt in hits[: a.show]:
        print(f"  {ts} {toks} {txt}")
    return 0 if total else 3


if __name__ == "__main__":
    sys.exit(main())
