#!/usr/bin/env python3
"""goal-title-check.py — the goal-title standard from the command line.

    check "<title>" [--json]
        Check one title: one line per broken rule with its fix, plus a suggested
        start when a safe edit exists. Exit 0 when clean, 1 when a rule is
        broken. Nothing is logged: a hand check is not a firing.

    report [--days N] [--samples K] [--json]
        Read the goal-title gate's firings from the gate-firings store: titles
        checked, how many broke a rule, counts per rule, site, decision and
        origin, and the K most recent titles per rule, so false alarms can be
        counted before a rule is listed in refuse_rules
        (core/config/goal-titles.yaml). Exit 0, or 3 when no store can be read:
        an unreadable store is not an empty one.

The standard and the rollout: core/config/conventions/goal-titles.md. Read-only.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from _paths import META_DIR, PROJECT_ROOT  # noqa: E402
from _gate_log import _SPOOL_NAME, firings_paths  # noqa: E402
from gates.goal_title import (GATE_ID, RULE_IDS, check, fix, load_config,  # noqa: E402
                              suggest)

EXIT_UNREADABLE = 3
_TS_FORMAT = "%Y-%m-%dT%H:%M:%S"
_SEGMENT_PREFIX = "gate-firings-"


# --- check -------------------------------------------------------------------

def cmd_check(title: str, as_json: bool) -> int:
    cfg = load_config(PROJECT_ROOT)
    findings = check(title, config=cfg)
    refusing = set(cfg.get("refuse_rules") or ())
    for f in findings:
        f["fix"] = fix(f["rule"], cfg)
        f["refuses"] = f["rule"] in refusing
    suggestion = suggest(title) if findings else None
    if as_json:
        print(json.dumps({"title": title, "findings": findings,
                          "suggestion": suggestion}, ensure_ascii=False, indent=2))
        return 1 if findings else 0
    if not findings:
        print("clean: meets the goal-title standard")
    else:
        print(f"breaks {len(findings)} rule(s) of the goal-title standard:")
        for f in findings:
            mark = " [refuses]" if f["refuses"] else ""
            print(f"  - {f['rule']}{mark} (rule {f['standard_rule']}): "
                  f"{f['detail']}; {f['fix']}")
        if suggestion:
            print(f"Suggested start: {suggestion!r}")
    print("(look-alike, rule 6, is checked only when a goal is written: it "
          "compares with the open goals)")
    return 1 if findings else 0


# --- report ------------------------------------------------------------------

def _segment_before(path: Path, since: datetime) -> bool:
    """True for a date segment written entirely before the window opened.

    A segment named for day D holds only rows written on or before D (the
    flush may carry yesterday's spooled rows into today's segment, never the
    reverse), so D < since.date() means every row in it is older than since.
    The legacy file has no date and is always read.
    """
    name = path.name
    if not name.startswith(_SEGMENT_PREFIX):
        return False
    try:
        day = datetime.strptime(name[len(_SEGMENT_PREFIX):-len(".jsonl")], "%Y-%m-%d")
    except ValueError:
        return False
    return day.date() < since.date()


def _records(path: Path, since: datetime, tally: Dict[str, int]) -> List[Dict[str, Any]]:
    """Goal-title records with ts >= since from one file. Counts bytes and
    malformed lines into `tally`; a read error counts the file as unreadable."""
    try:
        data = path.read_bytes()
    except OSError as exc:
        print(f"[goal-title-check] WARN: cannot read {path}: {exc}", file=sys.stderr)
        tally["unreadable_files"] += 1
        return []
    tally["files"] += 1
    tally["bytes"] += len(data)
    out = []
    for line in data.decode("utf-8", errors="replace").splitlines():
        if GATE_ID not in line:  # cheap pre-filter; the gate id is checked exactly below
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            tally["malformed"] += 1
            continue
        if not isinstance(rec, dict) or rec.get("gate_id") != GATE_ID:
            continue
        try:
            ts = datetime.strptime(str(rec.get("ts")), _TS_FORMAT)
        except ValueError:
            tally["malformed"] += 1
            continue
        if ts >= since:
            out.append(rec)
    return out


def _origin(rec: Dict[str, Any]) -> str:
    sig = (rec.get("extra") or {}).get("origin_signal")
    if not isinstance(sig, str) or not sig.strip():
        return "(none)"
    return sig.split(":", 1)[0].strip().lower() or "(none)"


def build_report(meta_dir: Optional[Path], days: int, samples: int,
                 now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """The report as a dict, or None when no gate-firings store can be read."""
    paths = firings_paths(meta_dir)
    if not paths:
        return None
    since = (now or datetime.now()) - timedelta(days=days)
    tally: Dict[str, int] = Counter()
    rows: List[Dict[str, Any]] = []
    for p in paths:
        if _segment_before(p, since):
            tally["skipped_old_segments"] += 1
            continue
        rows.extend(_records(p, since, tally))
    if tally["files"] == 0:
        return None
    rows.sort(key=lambda r: str(r.get("ts")), reverse=True)

    refusing = set(load_config(PROJECT_ROOT).get("refuse_rules") or ())
    decisions: Counter = Counter()
    sites: Dict[str, Counter] = defaultdict(Counter)
    rule_counts: Counter = Counter()
    origins: Counter = Counter()
    rule_samples: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    fired = 0
    for rec in rows:
        extra = rec.get("extra") or {}
        rules = [r for r in (extra.get("rules") or []) if isinstance(r, str)]
        site = str(extra.get("site") or "?")
        decisions[str(rec.get("decision"))] += 1
        sites[site]["checked"] += 1
        if rules:
            fired += 1
            sites[site]["fired"] += 1
            origins[_origin(rec)] += 1
        for rule in rules:
            rule_counts[rule] += 1
            if len(rule_samples[rule]) < samples:
                rule_samples[rule].append({
                    "ts": rec.get("ts"), "site": site, "decision": rec.get("decision"),
                    "title": extra.get("title"), "origin_signal": extra.get("origin_signal")})

    checked = len(rows)

    def rate(n: int, d: int) -> Optional[float]:
        return round(100.0 * n / d, 1) if d else None

    spool = (Path(meta_dir) if meta_dir is not None else None)
    spool_pending = 0
    if spool is not None and (spool / _SPOOL_NAME).is_file():
        tally_spool: Dict[str, int] = Counter()
        spool_pending = len(_records(spool / _SPOOL_NAME, since, tally_spool))
    return {
        "gate_id": GATE_ID,
        "window_days": days,
        "since": since.strftime(_TS_FORMAT),
        "files_read": tally["files"],
        "bytes_read": tally["bytes"],
        "unreadable_files": tally["unreadable_files"],
        "old_segments_skipped": tally["skipped_old_segments"],
        "malformed_lines": tally["malformed"],
        "spool_pending": spool_pending,
        "checked": checked,
        "fired": fired,
        "fired_pct": rate(fired, checked),
        "decisions": dict(decisions),
        "sites": {s: {"checked": c["checked"], "fired": c["fired"],
                      "fired_pct": rate(c["fired"], c["checked"])}
                  for s, c in sorted(sites.items())},
        "rules": {r: {"fired": rule_counts[r], "pct_of_checked": rate(rule_counts[r], checked),
                      "refuses": r in refusing} for r in RULE_IDS},
        "origins": dict(origins.most_common(10)),
        "samples": {r: rule_samples[r] for r in RULE_IDS if rule_samples[r]},
    }


def _print_report(rep: Dict[str, Any]) -> None:
    print(f"goal-title firings, last {rep['window_days']} day(s) (since {rep['since']})")
    print(f"  read {rep['files_read']} file(s), {rep['bytes_read']:,} bytes"
          f" ({rep['old_segments_skipped']} older segment(s) skipped,"
          f" {rep['malformed_lines']} malformed line(s), {rep['unreadable_files']} unreadable)")
    if rep["spool_pending"]:
        print(f"  {rep['spool_pending']} more firing(s) wait in this box's spool and are "
              f"not counted until the next flush")
    if not rep["checked"]:
        print("  no goal-title firings in the window: no title was written, or "
              "this box's firings have not been flushed yet")
        return
    print(f"  titles checked: {rep['checked']}   broke a rule: {rep['fired']}"
          f" ({rep['fired_pct']}%)")
    print("  decisions: " + ", ".join(f"{k} {v}" for k, v in sorted(rep["decisions"].items())))
    print("  by site: " + ", ".join(
        f"{s} {v['fired']}/{v['checked']} ({v['fired_pct']}%)" for s, v in rep["sites"].items()))
    if rep["origins"]:
        print("  flagged titles by origin: " + ", ".join(
            f"{k} {v}" for k, v in rep["origins"].items()))
    print()
    print(f"  {'rule':<12} {'fired':>6} {'% checked':>10}  refuses")
    for rule, v in rep["rules"].items():
        pct = "-" if v["pct_of_checked"] is None else f"{v['pct_of_checked']}%"
        print(f"  {rule:<12} {v['fired']:>6} {pct:>10}  {'yes' if v['refuses'] else 'no'}")
    if rep["samples"]:
        print()
        print("  Most recent flagged titles per rule. For each, decide: false alarm "
              "(meets the standard) or real.")
        for rule, items in rep["samples"].items():
            print(f"  {rule}:")
            for s in items:
                print(f"    {s['ts']}  {s['site']:<14} {s['title']!r}")


def cmd_report(days: int, samples: int, as_json: bool) -> int:
    rep = build_report(META_DIR, days, samples)
    if rep is None:
        print("[goal-title-check] no gate-firings store could be read (META_DIR "
              f"{META_DIR!s}); this is not a report of zero firings",
              file=sys.stderr)
        return EXIT_UNREADABLE
    if as_json:
        print(json.dumps(rep, ensure_ascii=False, indent=2))
    else:
        _print_report(rep)
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        prog="goal-title-check.sh",
        description="Check a goal title, or report the goal-title gate's firings.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    pc = sub.add_parser("check", help="check one title")
    pc.add_argument("title")
    pc.add_argument("--json", action="store_true")
    pr = sub.add_parser("report", help="count the gate's firings for false-alarm review")
    pr.add_argument("--days", type=int, default=7)
    pr.add_argument("--samples", type=int, default=5)
    pr.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "check":
        return cmd_check(args.title, args.json)
    if args.days < 1 or args.samples < 0:
        ap.error("--days must be >= 1 and --samples >= 0")
    return cmd_report(args.days, args.samples, args.json)


if __name__ == "__main__":
    sys.exit(main())
