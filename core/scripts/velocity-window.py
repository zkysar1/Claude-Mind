#!/usr/bin/env python3
"""The newest improvement-velocity entries, summarised for evolve and boot.

aspirations-evolve Step 0.7 ran `meta-read.sh improvement-velocity.yaml` to
look at "the last 20 entries", and /boot ran the same read for "the last 5
entries for trend". That read prints the WHOLE store into context: one entry
is appended per goal close, so the file holds thousands of entries (measured
1,012,813 bytes on 2026-08-10, n=9912 on 2026-08-28, both from the store's own
history in agent journals). The model then had to find the tail and average it.

This script reads the store once and prints only the window:

  * the newest N entries in the store's own order (the order meta-impk.sh
    compute and the stored rolling_averages use, so the three agree), with the
    dates they carry;
  * the window's mean learning_value, beside the stored rolling_averages;
  * the window split by active_meta_changes: for each mc id, how many entries
    ran under it and their mean, plus the entries that ran under none. This is
    the "velocity segment" evolve cross-references with meta-log signals.

An entry whose learning_value is not a number is shown but left out of every
mean and counted. Dates that go backwards inside the window are counted, since
the store's order and its dates should agree. The model still judges what the
numbers mean.

Usage:
    velocity-window.sh [--last 20] [--path PATH] [--json]

Exit codes: 0 report printed (an absent store is status "absent");
2 the store exists but cannot be read or parsed, or the meta root cannot be
resolved.
"""

import argparse
import json
import sys
from pathlib import Path

FIELDS = ("goal_id", "date", "learning_value", "category", "active_meta_changes")


class ReadError(Exception):
    pass


def default_path():
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from _paths import META_DIR
    except Exception as e:  # unresolvable meta root
        raise ReadError("meta root unresolved: %s" % e)
    if not META_DIR:
        raise ReadError("meta root unresolved: no meta path configured")
    return Path(META_DIR) / "improvement-velocity.yaml"


def load(path):
    """-> (entries, rolling_averages, status)."""
    p = Path(path)
    if not p.exists():
        return [], {}, "absent"
    try:
        raw = p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise ReadError("cannot read %s: %s" % (p, e))
    if "\x00" in raw:
        # Same guard as meta-impk (): a half-synced replica reads as NULs.
        raise ReadError("%s: %d NUL bytes (sync corruption)" % (p.name, raw.count("\x00")))
    try:
        import yaml
    except ImportError:
        raise ReadError("PyYAML not installed")
    try:
        data = yaml.load(raw, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    except yaml.YAMLError as e:
        raise ReadError("cannot parse %s: %s" % (p.name, str(e).splitlines()[0]))
    if data is None:
        return [], {}, "ok"
    if not isinstance(data, dict):
        raise ReadError("%s: top level is %s, expected a mapping" % (p.name, type(data).__name__))
    entries = data.get("entries") or []
    if not isinstance(entries, list):
        raise ReadError("%s: entries is %s, expected a list" % (p.name, type(entries).__name__))
    ra = data.get("rolling_averages") or {}
    return entries, (ra if isinstance(ra, dict) else {}), "ok"


def number(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    return None


def mean(vals):
    return round(sum(vals) / len(vals), 4) if vals else None


def build(path, last):
    entries, stored, status = load(path)
    kept = entries[-last:] if last > 0 else []
    rows, values, non_numeric, not_mapping, backwards = [], [], 0, 0, 0
    by_change, without = {}, []
    prev_date = None
    for e in kept:
        if not isinstance(e, dict):
            not_mapping += 1
            continue
        rows.append({k: e.get(k) for k in FIELDS if e.get(k) is not None})
        d = e.get("date")
        if isinstance(d, str):
            if prev_date is not None and d < prev_date:
                backwards += 1
            prev_date = d
        v = number(e.get("learning_value"))
        if v is None:
            non_numeric += 1
            continue
        values.append(v)
        mcs = e.get("active_meta_changes")
        mcs = [str(m) for m in mcs if m] if isinstance(mcs, list) else []
        if not mcs:
            without.append(v)
        for m in dict.fromkeys(mcs):
            by_change.setdefault(m, []).append(v)
    dates = [r["date"] for r in rows if isinstance(r.get("date"), str)]
    return {
        "status": status,
        "path": str(path),
        "total_entries": len(entries),
        "last": last,
        "in_window": len(rows),
        "window_start": dates[0] if dates else None,
        "window_end": dates[-1] if dates else None,
        "window_mean": mean(values),
        "stored_rolling_averages": stored,
        "by_meta_change": {m: {"count": len(v), "mean": mean(v)}
                           for m, v in sorted(by_change.items(),
                                              key=lambda kv: (-len(kv[1]), kv[0]))},
        "without_meta_change": {"count": len(without), "mean": mean(without)},
        "non_numeric": non_numeric,
        "not_mapping": not_mapping,
        "dates_backwards": backwards,
        "entries": rows,
    }


def fmt(v):
    return "-" if v is None else "%.4f" % v


def render(rep):
    out = ["velocity window: last %d of %d entries (%s to %s), mean %s"
           % (rep["in_window"], rep["total_entries"], rep["window_start"] or "-",
              rep["window_end"] or "-", fmt(rep["window_mean"]))]
    if rep["status"] != "ok":
        out.append("store %s: %s" % (rep["status"], rep["path"]))
    if rep["stored_rolling_averages"]:
        out.append("stored rolling averages: " + ", ".join(
            "%s %s" % kv for kv in sorted(rep["stored_rolling_averages"].items())))
    for m, g in rep["by_meta_change"].items():
        out.append("under %s: %d, mean %s" % (m, g["count"], fmt(g["mean"])))
    if rep["by_meta_change"]:
        w = rep["without_meta_change"]
        out.append("under no meta change: %d, mean %s" % (w["count"], fmt(w["mean"])))
    for r in rep["entries"]:
        lv = r.get("learning_value")
        mcs = r.get("active_meta_changes")
        out.append("  %s %s %s%s" % (r.get("date", "-"), r.get("goal_id", "-"),
                                     "-" if lv is None else lv,
                                     " [%s]" % ",".join(map(str, mcs)) if mcs else ""))
    notes = []
    if rep["non_numeric"]:
        notes.append("%d non-numeric learning_value" % rep["non_numeric"])
    if rep["not_mapping"]:
        notes.append("%d entries not mappings" % rep["not_mapping"])
    if rep["dates_backwards"]:
        notes.append("%d dates go backwards" % rep["dates_backwards"])
    if notes:
        out.append("not averaged or out of order: " + "; ".join(notes))
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--last", type=int, default=20, help="newest N entries (default 20)")
    ap.add_argument("--path", help="store path (default: <meta>/improvement-velocity.yaml)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.last < 0:
        ap.error("--last must be 0 or more")
    try:
        path = Path(args.path) if args.path else default_path()
        rep = build(path, args.last)
    except ReadError as e:
        print("velocity-window: %s (window UNMEASURED)" % e, file=sys.stderr)
        return 2
    print(json.dumps(rep, indent=2, ensure_ascii=False) if args.json else render(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
