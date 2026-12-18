#!/usr/bin/env python3
"""goal-description-report.py — measure goal descriptions before writing a
standard for them.

    goal-description-report.sh [--source world|agent|both] [--all-statuses]
                               [--include-recurring] [--samples K] [--json]

Titles got a standard (core/config/conventions/goal-titles.md) after their
faults were counted. This script does the counting for descriptions. It reads
the goals of the active aspirations through the daemon and reports, for open
non-recurring goals by default:

  length    median, p75, p90, p99 and max in characters, how many run past
            2,000 / 4,000 / 8,000 / 16,000, and the K longest;
  signals   for each candidate fault below: how many goals show it, their share,
            how many of them also set progress_note, the origins that filed them
            (the origin_signal head), and the K most recently created examples.

Candidate faults. None is a rule yet: count the false alarms in the samples
before a standard names one.

  empty            no description
  short            1-79 characters, under the description_length advisory's floor
  appended-notes   notes appended after filing: goal-field-append.sh ends each
                   one with an "[appended:<marker>]" line. A running log
                   belongs in progress_note.
  dated-lines      3 or more lines that start with a date: a log written by hand
  rotated          the field outgrew goal-field-append.sh's size bound and its
                   oldest notes were moved out
  opens-with-refs  references fill 40% or more of the first 160 characters,
                   where the task should be: ids, PR numbers, commit hashes,
                   dates, file names, paths and pasted markers (the tokens the
                   title standard keeps out of titles)

Recurring goals are left out by default: a recurring goal's title is its spec,
which is why the description_length advisory exempts them too. Goals of paused
or archived aspirations are not read.

Exit 0 when every requested queue was read, 3 when one could not be. The
report then covers the queues that were read and names the one that was not:
an unreadable queue is not an empty one. Read-only.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import _rt  # noqa: E402
from _paths import assert_world_dir  # noqa: E402

assert_world_dir("goal-description-report")  # aspirations builds paths from it on import
from aspirations import TERMINAL_GOAL_STATUSES  # noqa: E402
from gates.description_length import DESCRIPTION_LENGTH_MIN_CHARS  # noqa: E402
from gates.goal_title import reference_spans  # noqa: E402


def _load_append_contract():
    """goal-field-append.py owns the appended-note line and the rotation
    notice. A hyphenated file is not importable by name."""
    path = SCRIPTS / "goal-field-append.py"
    spec = importlib.util.spec_from_file_location("_goal_field_append", path)
    if spec is None or spec.loader is None:  # pragma: no cover - defensive
        raise ImportError(f"cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_gfa = _load_append_contract()
is_appended_line = _gfa.is_block_boundary
ROTATE_NOTICE_HEAD = _gfa.ROTATE_NOTICE_HEAD

EXIT_UNREADABLE = 3
SIGNALS = ("empty", "short", "appended-notes", "dated-lines", "rotated",
           "opens-with-refs")
LENGTH_MARKS = (2000, 4000, 8000, 16000)
OPENING_CHARS = 160
REF_SHARE = 0.4
LOG_DATE_LINES = 3
SOURCES = {"world": ("world",), "agent": ("agent",), "both": ("world", "agent")}
# A line that opens with a date, after list or emphasis marks and at most one
# word: "- 2026-12-01: ...", "**2026-12-01**", "Update 2026-12-01 ...".
_DATE_LINE = re.compile(r"^\W*(?:\w+:?\s+)?20\d\d-\d\d-\d\d")

Reader = Callable[[str], Tuple[Optional[List[Any]], int, Optional[str]]]


def read_queue(source: str) -> Tuple[Optional[List[Any]], int, Optional[str]]:
    """(aspirations, bytes read, error) for one queue's active aspirations.
    The aspirations are None when the queue could not be read."""
    try:
        raw = _rt.aspirations_read(source=source, active=True)
    except _rt.RtError as exc:
        return None, 0, str(exc)
    data = _rt.tolerant_decode_aggregate(f"[goal-description-report] {source}", raw)
    if isinstance(data, dict):
        data = data.get("aspirations")
    return list(data or []), len((raw or "").encode("utf-8")), None


def measure(description: str) -> Dict[str, Any]:
    """The numbers one description is judged on."""
    text = description.strip()
    lines = text.split("\n")
    rotated = text.startswith(ROTATE_NOTICE_HEAD)
    # A rotated field opens with the rotation notice; the task statement follows it.
    body = text.split("\n\n", 1)[1] if rotated and "\n\n" in text else (
        "" if rotated else text)
    opening = " ".join(body.split())[:OPENING_CHARS]
    covered = sum(end - start for start, end in reference_spans(opening))
    return {
        "length": len(text),
        "appended_notes": sum(1 for ln in lines if is_appended_line(ln)),
        "dated_lines": sum(1 for ln in lines if _DATE_LINE.match(ln)),
        "rotated": rotated,
        "ref_share": round(covered / len(opening), 3) if opening else 0.0,
        "opening": opening,
    }


def signals_of(m: Dict[str, Any]) -> List[str]:
    """The candidate faults a measured description shows."""
    found = []
    if m["length"] == 0:
        found.append("empty")
    elif m["length"] < DESCRIPTION_LENGTH_MIN_CHARS:
        found.append("short")
    if m["appended_notes"]:
        found.append("appended-notes")
    if m["dated_lines"] >= LOG_DATE_LINES:
        found.append("dated-lines")
    if m["rotated"]:
        found.append("rotated")
    if m["ref_share"] >= REF_SHARE:
        found.append("opens-with-refs")
    return found


def _origin(goal: Dict[str, Any]) -> str:
    sig = goal.get("origin_signal")
    if not isinstance(sig, str) or not sig.strip():
        return "(none)"
    return sig.split(":", 1)[0].strip().lower() or "(none)"


def _has_progress_note(goal: Dict[str, Any]) -> bool:
    note = goal.get("progress_note")
    return bool(note.strip()) if isinstance(note, str) else bool(note)


def _nearest_rank(sorted_values: List[int], pct: float) -> Optional[int]:
    if not sorted_values:
        return None
    return sorted_values[max(0, math.ceil(pct / 100 * len(sorted_values)) - 1)]


def _sample(row: Dict[str, Any]) -> Dict[str, Any]:
    goal, m = row["goal"], row["m"]
    return {"goal_id": goal.get("id"), "source": row["source"],
            "status": goal.get("status"), "created_at": goal.get("created_at"),
            "origin": _origin(goal), "length": m["length"],
            "appended_notes": m["appended_notes"], "ref_share": m["ref_share"],
            "title": goal.get("title"), "opening": m["opening"][:120]}


def build_report(sources: Iterable[str], *, all_statuses: bool = False,
                 include_recurring: bool = False, samples: int = 5,
                 reader: Reader = read_queue) -> Dict[str, Any]:
    """The report as a dict. A queue that could not be read is listed with
    read: false and its error, and contributes no goals."""
    queues: Dict[str, Dict[str, Any]] = {}
    rows: List[Dict[str, Any]] = []
    left_out: Counter = Counter()
    for source in sources:
        asps, nbytes, error = reader(source)
        if asps is None:
            queues[source] = {"read": False, "error": error}
            continue
        goals = 0
        for asp in asps:
            if not isinstance(asp, dict):
                continue
            for goal in asp.get("goals") or []:
                if not isinstance(goal, dict):
                    continue
                goals += 1
                if not all_statuses and goal.get("status") in TERMINAL_GOAL_STATUSES:
                    left_out["closed"] += 1
                    continue
                if not include_recurring and goal.get("recurring"):
                    left_out["recurring"] += 1
                    continue
                desc = goal.get("description")
                if desc is not None and not isinstance(desc, str):
                    left_out["not_text"] += 1  # stored as a JSON value, not text
                    continue
                rows.append({"source": source, "goal": goal, "m": measure(desc or ""),
                             "has_pn": _has_progress_note(goal)})
        queues[source] = {"read": True, "bytes": nbytes, "aspirations": len(asps),
                          "goals": goals}

    n = len(rows)

    def pct(k: int) -> Optional[float]:
        return round(100.0 * k / n, 1) if n else None

    def newest(rs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return sorted(rs, key=lambda r: str(r["goal"].get("created_at") or ""),
                      reverse=True)

    lengths = sorted(r["m"]["length"] for r in rows)
    over = {str(mark): sum(1 for x in lengths if x > mark) for mark in LENGTH_MARKS}
    by_signal: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in rows:
        for s in signals_of(r["m"]):
            by_signal[s].append(r)
    longest = sorted(rows, key=lambda r: r["m"]["length"], reverse=True)
    pn_set = sum(1 for r in rows if r["has_pn"])
    return {
        "scope": {"sources": list(queues), "statuses": "all" if all_statuses else "open",
                  "recurring": include_recurring},
        "queues": queues,
        "in_scope": n,
        "left_out": {k: left_out[k] for k in ("closed", "recurring", "not_text")},
        "length": {
            "median": _nearest_rank(lengths, 50), "p75": _nearest_rank(lengths, 75),
            "p90": _nearest_rank(lengths, 90), "p99": _nearest_rank(lengths, 99),
            "max": lengths[-1] if lengths else None,
            "over": {mark: {"goals": c, "pct": pct(c)} for mark, c in over.items()},
        },
        "progress_note_set": pn_set,
        "progress_note_pct": pct(pn_set),
        "signals": {s: {"goals": len(by_signal[s]), "pct": pct(len(by_signal[s])),
                        "with_progress_note": sum(1 for r in by_signal[s] if r["has_pn"]),
                        "origins": dict(Counter(_origin(r["goal"])
                                                for r in by_signal[s]).most_common(5))}
                    for s in SIGNALS},
        "samples": {s: [_sample(r) for r in newest(by_signal[s])[:samples]]
                    for s in SIGNALS if by_signal[s] and samples},
        "longest": [_sample(r) for r in longest[:samples]],
    }


def _print_sample(it: Dict[str, Any]) -> None:
    print(f"    {it['goal_id']} ({it['source']}, {it['length']:,} chars, created "
          f"{it['created_at'] or '?'}, origin {it['origin']}) {it['title']!r}")
    print(f"      starts: {it['opening']!r}")


def _print_report(rep: Dict[str, Any]) -> None:
    scope = rep["scope"]
    print(f"Goal descriptions: {scope['statuses']} goals of active aspirations, "
          f"recurring goals {'included' if scope['recurring'] else 'left out'}")
    for source, q in rep["queues"].items():
        if q["read"]:
            print(f"  {source}: read {q['bytes']:,} bytes, {q['aspirations']} "
                  f"aspiration(s), {q['goals']} goal(s)")
        else:
            print(f"  {source}: NOT READ ({q['error']}); this is not an empty queue")
    lo = rep["left_out"]
    print(f"  in scope: {rep['in_scope']} goal(s); left out: {lo['closed']} closed, "
          f"{lo['recurring']} recurring, {lo['not_text']} whose description is not text")
    if not rep["in_scope"]:
        return
    ln = rep["length"]
    print(f"  length in characters: median {ln['median']:,}, p75 {ln['p75']:,}, "
          f"p90 {ln['p90']:,}, p99 {ln['p99']:,}, max {ln['max']:,}")
    print("  longer than " + ", ".join(
        f"{int(mark):,}: {v['goals']} ({v['pct']}%)" for mark, v in ln["over"].items()))
    print(f"  progress_note set: {rep['progress_note_set']} ({rep['progress_note_pct']}%)")
    print()
    print(f"  {'signal':<16} {'goals':>6} {'share':>7} {'+progress_note':>15}  top origins")
    for s, v in rep["signals"].items():
        share = "-" if v["pct"] is None else f"{v['pct']}%"
        origins = ", ".join(f"{k} {c}" for k, c in v["origins"].items())
        print(f"  {s:<16} {v['goals']:>6} {share:>7} {v['with_progress_note']:>15}  {origins}")
    if rep["samples"]:
        print()
        print("  Most recently created goals per signal. For each, decide: false alarm or real.")
        for s, items in rep["samples"].items():
            print(f"  {s}:")
            for it in items:
                _print_sample(it)
    if rep["longest"]:
        print()
        print("  Longest descriptions:")
        for it in rep["longest"]:
            _print_sample(it)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        prog="goal-description-report.sh",
        description="Measure goal descriptions: length, running logs, and "
                    "references where the task should be.")
    ap.add_argument("--source", choices=sorted(SOURCES), default="both",
                    help="which goal queue to read (default: both)")
    ap.add_argument("--all-statuses", action="store_true",
                    help="include closed goals that are still in active aspirations")
    ap.add_argument("--include-recurring", action="store_true",
                    help="include recurring goals")
    ap.add_argument("--samples", type=int, default=5,
                    help="examples per signal, and longest descriptions (default: 5)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.samples < 0:
        ap.error("--samples must be >= 0")
    rep = build_report(SOURCES[args.source], all_statuses=args.all_statuses,
                       include_recurring=args.include_recurring,
                       samples=args.samples, reader=read_queue)
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        _print_report(rep)
    unread = [s for s, q in rep["queues"].items() if not q["read"]]
    if unread:
        print(f"[goal-description-report] could not read: {', '.join(unread)}; an "
              "unreadable queue is not an empty one", file=sys.stderr)
        return EXIT_UNREADABLE
    return 0


if __name__ == "__main__":
    sys.exit(main())
