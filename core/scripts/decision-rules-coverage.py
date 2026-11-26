#!/usr/bin/env python3
"""decision-rules-coverage.py - liveness gate for reflect-maintain Step 2.55 ().

Step 2.55 retires a Decision Rule whose `applied` counter reads 0 or is absent, and the counter's
only writer is agent self-report (aspirations-execute Phase 4.04): absent means UNMEASURED, not
UNUSED. This census asks whether the counter is live and prints ONE JSON line whose "verdict"
Step 2.55 must obey. Anything but "verdict": "GO" (SKIP, a crash, no line at all) means retire
nothing: a gate that authorises a destructive step treats "measured nothing" as blocking.

GO needs ALL of:
  coverage     the share of rules carrying an applied stamp is >= --floor. The unstamped share
               is what the lane would retire, so the floor caps its blast radius.
  counter age  the earliest stamp is >= --retire-days old, so every rule old enough to retire
               had a full window under a live counter.
  freshness    the latest stamp is <= --fresh-days old: the writer is still writing.
  readable     every node file was read.
Rules are counted with decision-rule-retire.py's own grammar, so the census measures exactly
what the lane would delete. Read-only; exits 0 whatever the verdict.
WHY these three conditions and this floor: core/config/rationale/decision-rule-retirement-gate.md
"""
import argparse
import datetime
import importlib.util
import json
import os
import re
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
# The stamp decision-rules-increment.py appends to a rule's line: " \u2014 applied: N (YYYY-MM-DD)".
STAMP = re.compile(r"\s\u2014\s+applied:\s*(\d+)\s*\((\d{4}-\d{2}-\d{2})\)\s*$")


def load_retire():
    """decision-rule-retire.py: the lane's deleter, whose rule grammar (_spans) and reader (_read)
    this census reuses so that what is counted is what could be deleted."""
    spec = importlib.util.spec_from_file_location("decision_rule_retire", SCRIPTS / "decision-rule-retire.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def stamp_of(rule_lines):
    """(applied, date) from a rule's stamp, or None when no line of the rule carries one."""
    found = [(int(m.group(1)), m.group(2)) for m in map(STAMP.search, rule_lines) if m]
    return (max(n for n, _ in found), max(d for _, d in found)) if found else None


def census(tree, retire):
    out = {"dr_files": 0, "rules": 0, "rules_with_stamp": 0, "rules_applied_ge1": 0,
           "unreadable_files": 0, "earliest_stamp": None, "latest_stamp": None}
    for root, dirs, names in os.walk(tree):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))   # .archive holds retired rules
        for name in sorted(names):
            if not name.endswith(".md"):
                continue
            try:
                lines = retire._read(Path(root) / name)[0].split("\n")
            except (OSError, UnicodeDecodeError):
                out["unreadable_files"] += 1
                continue
            spans = retire._spans(lines)
            if spans is None:
                continue
            out["dr_files"] += 1
            for i, j in spans:
                out["rules"] += 1
                stamp = stamp_of(lines[i:j])
                if stamp is None:
                    continue
                out["rules_with_stamp"] += 1
                out["rules_applied_ge1"] += stamp[0] >= 1
                out["earliest_stamp"] = min(filter(None, (out["earliest_stamp"], stamp[1])))
                out["latest_stamp"] = max(filter(None, (out["latest_stamp"], stamp[1])))
    return out


def judge(res, floor, retire_days, fresh_days, today):
    """Fill coverage and ages into res and set verdict + reason. GO only when nothing blocks."""
    res["coverage_pct"] = round(100.0 * res["rules_with_stamp"] / res["rules"], 2) if res["rules"] else None
    days = lambda d: (today - datetime.date.fromisoformat(d)).days if d else None  # noqa: E731
    res["counter_age_days"] = days(res["earliest_stamp"])
    res["days_since_last_stamp"] = days(res["latest_stamp"])
    blockers = []
    if res["unreadable_files"]:
        blockers.append("unmeasured: %d node file(s) unreadable" % res["unreadable_files"])
    if not res["rules"]:
        blockers.append("unmeasured: no Decision Rules found")
    elif res["coverage_pct"] < floor:
        blockers.append("coverage %s%% is below the %s%% floor: an absent stamp is unmeasured, not unused"
                        % (res["coverage_pct"], floor))
    if res["counter_age_days"] is None or res["counter_age_days"] < retire_days:
        blockers.append("the counter is younger than the %d-day retirement window" % retire_days)
    if res["days_since_last_stamp"] is None or res["days_since_last_stamp"] > fresh_days:
        blockers.append("the counter has not written in the last %d days" % fresh_days)
    if blockers:
        res.update(verdict="SKIP", reason="; ".join(blockers))
    else:
        res.update(verdict="GO", reason="counter live: coverage %s%%, writing for %d days, last stamp %d days ago"
                   % (res["coverage_pct"], res["counter_age_days"], res["days_since_last_stamp"]))
    return res


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tree", default=None, help="knowledge tree dir (default: $WORLD_PATH/knowledge/tree)")
    ap.add_argument("--floor", type=float, default=25.0, help="minimum share of rules carrying a stamp, in percent")
    ap.add_argument("--retire-days", type=int, default=60, help="the lane's age window; the counter must be this old")
    ap.add_argument("--fresh-days", type=int, default=7, help="the latest stamp may be at most this old")
    ap.add_argument("--today", default=None, help="YYYY-MM-DD override (tests)")
    args = ap.parse_args()
    tree = args.tree or os.path.join(os.environ.get("WORLD_PATH", ""), "knowledge", "tree")
    res = {"tree": tree, "floor_pct": args.floor, "retire_days": args.retire_days, "fresh_days": args.fresh_days}
    try:
        if not os.path.isdir(tree):
            raise FileNotFoundError("tree directory not readable")
        today = datetime.date.fromisoformat(args.today) if args.today else datetime.date.today()
        res.update(census(tree, load_retire()))
        judge(res, args.floor, args.retire_days, args.fresh_days, today)
    except Exception as exc:  # noqa: BLE001 - any failure is "unmeasured", which must read as SKIP
        res.update(verdict="SKIP", reason="unmeasured: %s: %s" % (type(exc).__name__, exc))
    print(json.dumps(res, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
