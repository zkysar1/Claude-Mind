#!/usr/bin/env python3
"""The newest meta-log records, grouped for the evolve engine's diagnosis.

aspirations-evolve Step 0.7 used to run `meta-cat.sh meta-log.jsonl`, which
prints the WHOLE store into context, to "review the last 20 entries" and
cluster them by strategy_file. Three things went wrong with that by hand:

  * the store is append-ordered, not date-ordered, and the union merge can
    reorder lines (meta-strategies.md, g-115-3534), so the file's tail is not
    the newest 20;
  * dates come in two shapes (date-only and full ISO) and some records have
    none;
  * only CHANGE records (written by meta-set.sh) carry strategy_file. SIGNAL
    records (meta_spark, meta_signal, ...) carry an `event` instead, so
    "cluster signals by strategy_file" had nothing to cluster on.

This script orders by the record's day (file order breaks ties inside a day,
since a date-only record has no time to compare), keeps the newest N, and
groups them: changes by strategy_file, signals by event. Records with no
usable date are counted, never placed. The model still decides which
strategy area is underperforming.

Usage:
    meta-log-window.sh [--last 20] [--log PATH] [--json]

Exit codes: 0 report printed (an absent store is status "absent");
2 the store exists but cannot be read, or the meta root cannot be resolved.
"""

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

DAY_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")
INSIGHT_CHARS = 200
ROLLBACK_MARK = "BACKPRESSURE ROLLBACK"


class ReadError(Exception):
    pass


def default_log_path():
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from _paths import META_DIR
    except Exception as e:  # unresolvable meta root
        raise ReadError("meta root unresolved: %s" % e)
    if not META_DIR:
        raise ReadError("meta root unresolved: no meta path configured")
    return Path(META_DIR) / "meta-log.jsonl"


def load(path):
    """-> (records [(index, rec)], bad_lines, status)."""
    p = Path(path)
    if not p.exists():
        return [], 0, "absent"
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as e:
        raise ReadError("cannot read %s: %s" % (p, e))
    records, bad = [], 0
    for i, line in enumerate(text.splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            bad += 1
            continue
        if not isinstance(rec, dict):
            bad += 1
            continue
        records.append((i, rec))
    return records, bad, "ok"


def record_day(rec):
    m = DAY_RE.match(str(rec.get("date") or ""))
    return m.group(1) if m else None


def window(records, last):
    """Newest `last` dated records, oldest first, plus the undated count."""
    dated, undated = [], 0
    for i, rec in records:
        day = record_day(rec)
        if day is None:
            undated += 1
        else:
            dated.append((day, i, rec))
    dated.sort(key=lambda t: (t[0], t[1]))
    kept = dated[-last:] if last > 0 else []
    return kept, undated


def group(kept):
    changes, signals, other = {}, {}, 0
    for day, _, rec in kept:
        sf = rec.get("strategy_file")
        ev = rec.get("event")
        if sf:
            g = changes.setdefault(str(sf), {"count": 0, "fields": Counter(),
                                             "meta_change_ids": [], "rollbacks": 0})
            g["count"] += 1
            if rec.get("field"):
                g["fields"][str(rec["field"])] += 1
            if rec.get("meta_change_id"):
                g["meta_change_ids"].append(str(rec["meta_change_id"]))
            if ROLLBACK_MARK in str(rec.get("reason") or ""):
                g["rollbacks"] += 1
        elif ev:
            g = signals.setdefault(str(ev), {"count": 0, "goal_ids": [], "insights": []})
            g["count"] += 1
            if rec.get("goal_id"):
                g["goal_ids"].append(str(rec["goal_id"]))
            ins = rec.get("insight")
            if ins:
                g["insights"].append({"date": day, "text": str(ins)[:INSIGHT_CHARS]})
        else:
            other += 1
    for g in changes.values():
        g["fields"] = dict(sorted(g["fields"].items(), key=lambda kv: (-kv[1], kv[0])))
    order = lambda d: dict(sorted(d.items(), key=lambda kv: (-kv[1]["count"], kv[0])))
    return order(changes), order(signals), other


def build(path, last):
    records, bad, status = load(path)
    kept, undated = window(records, last)
    changes, signals, other = group(kept)
    return {
        "status": status,
        "path": str(path),
        "total_records": len(records),
        "bad_lines": bad,
        "undated": undated,
        "last": last,
        "in_window": len(kept),
        "window_start": kept[0][0] if kept else None,
        "window_end": kept[-1][0] if kept else None,
        "changes_by_strategy_file": changes,
        "signals_by_event": signals,
        "other": other,
    }


def render(rep):
    out = ["meta-log window: %d of %d records (%s to %s)"
           % (rep["in_window"], rep["total_records"],
              rep["window_start"] or "-", rep["window_end"] or "-")]
    if rep["status"] != "ok":
        out.append("store %s: %s" % (rep["status"], rep["path"]))
    for sf, g in rep["changes_by_strategy_file"].items():
        fields = ", ".join("%s x%d" % kv for kv in g["fields"].items()) or "-"
        out.append("CHANGE %s: %d (%s)%s" % (sf, g["count"], fields,
                   ", %d rollbacks" % g["rollbacks"] if g["rollbacks"] else ""))
    for ev, g in rep["signals_by_event"].items():
        out.append("SIGNAL %s: %d" % (ev, g["count"]))
        for ins in g["insights"]:
            out.append("  %s %s" % (ins["date"], ins["text"]))
    if rep["other"]:
        out.append("other records: %d" % rep["other"])
    if rep["undated"] or rep["bad_lines"]:
        out.append("not placed: %d undated, %d bad lines" % (rep["undated"], rep["bad_lines"]))
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--last", type=int, default=20, help="newest N dated records (default 20)")
    ap.add_argument("--log", help="meta-log path (default: <meta>/meta-log.jsonl)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.last < 0:
        ap.error("--last must be 0 or more")
    try:
        path = Path(args.log) if args.log else default_log_path()
        rep = build(path, args.last)
    except ReadError as e:
        print("meta-log-window: %s (window UNMEASURED)" % e, file=sys.stderr)
        return 2
    print(json.dumps(rep, indent=2, ensure_ascii=False) if args.json else render(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
