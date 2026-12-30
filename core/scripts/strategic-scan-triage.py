#!/usr/bin/env python3
"""strategic-scan-triage — the mechanical half of /aspirations-strategic-scan Phase S5.

S5 routes the scan's signals by severity: HIGH become "Investigate:" goals,
MEDIUM go to /create-aspiration as scan_context, LOW are stored in working
memory (`strategic_scan_signals`) for the spark and create-aspiration, and the
scan is journaled in the evolution log. The skill had the model sort the
signals, cap them at strategic_scan.max_signals_per_scan, split them three ways,
build the LOW payload and the journal record by hand, and compose each HIGH
goal's JSON. This command does all of that except two judgment calls, which
stay with the model: the aspiration a HIGH goal goes under, and whether a
similar title already exists there.

INPUT: the signals as a JSON list on stdin, each {severity, type, description,
...}. A signal whose severity is not HIGH, MEDIUM or LOW is reported and left
out, never guessed.

WRITES (skipped with --dry-run): the LOW list to `wm-set.sh
strategic_scan_signals` (only when there are LOW signals) and one
`evolution-log-append.sh` row. It never files a goal.

OUTPUT (JSON): counts, the top five lines to print, the HIGH signals each with
the goal body S5 files (title, description, priority, participants,
origin_signal, and category when the signal carries one), the MEDIUM list to
pass as scan_context, and what each write returned.

Exit: 0 routed; 3 no signals (nothing written); 1 a write failed (the rest of
the output still stands); 2 usage (stdin is not a JSON list).
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import date
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from _runtime_bash import bash_cmd  # noqa: E402  # guard-580: never a bare "bash"

ORDER = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
DEFAULT_MAX = 10


def configured_max():
    """strategic_scan.max_signals_per_scan from core/config/aspirations.yaml, or the default."""
    try:
        import yaml
        cfg = yaml.safe_load((SCRIPT_DIR.parent / "config" / "aspirations.yaml")
                             .read_text(encoding="utf-8")) or {}
        v = (cfg.get("strategic_scan") or {}).get("max_signals_per_scan")
        return int(v) if v else DEFAULT_MAX
    except Exception:  # noqa: BLE001
        return DEFAULT_MAX


def _write(script, *args, stdin):
    try:
        proc = subprocess.run(bash_cmd(SCRIPT_DIR / script, *args), input=stdin,
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=120)
    except Exception as e:  # noqa: BLE001
        return False, str(e)
    return proc.returncode == 0, (proc.stderr or proc.stdout).strip()[:200]


def high_goal(signal):
    body = {
        "title": "Investigate: " + str(signal.get("description", ""))[:80],
        "description": ("Strategic scan detected: %s\nEvidence: %s\nAction: Investigate root cause "
                        "and determine corrective action." % (signal.get("description", ""),
                                                             signal.get("evidence", ""))),
        "status": "pending",
        "priority": "MEDIUM",  # the signal's severity orders the scan; HIGH is the filer's word
        "participants": ["agent"],
        "origin_signal": "investigate:strategic-scan-%s" % signal.get("type", "signal"),
    }
    if signal.get("category"):
        body["category"] = signal["category"]
    return body


def triage(signals, cap, trigger, write=None, today=None):
    """(rc, result)."""
    write = write or _write
    bad = [s for s in signals if not isinstance(s, dict) or s.get("severity") not in ORDER]
    good = sorted((s for s in signals if s not in bad), key=lambda s: ORDER[s["severity"]])[:cap]
    if not good:
        return 3, {"signals": 0, "line": ">> Strategic scan (%s): no signals -- environment is healthy"
                   % trigger, "unrecognized": len(bad)}
    high = [s for s in good if s["severity"] == "HIGH"]
    medium = [s for s in good if s["severity"] == "MEDIUM"]
    low = [s for s in good if s["severity"] == "LOW"]
    result = {
        "signals": len(good), "high": len(high), "medium": len(medium), "low": len(low),
        "dropped_by_cap": max(0, len(signals) - len(bad) - cap), "unrecognized": len(bad),
        "lines": [">> Strategic scan (%s): %d signal(s) detected" % (trigger, len(good))] +
                 ["  [%s] %s: %s" % (s["severity"], s.get("type"), s.get("description")) for s in good[:5]],
        "high_goals": [{"signal": s, "goal": high_goal(s), "aspiration": s.get("aspiration")} for s in high],
        "scan_context": medium,
        "writes": {},
    }
    ok = True
    if low:
        payload = [{"type": s.get("type"), "description": s.get("description"),
                    "categories": s.get("categories", []), "nodes": s.get("nodes", [])} for s in low]
        done, said = write("wm-set.sh", "strategic_scan_signals", stdin=json.dumps(payload))
        result["writes"]["strategic_scan_signals"] = "stored" if done else "FAILED: " + said
        ok &= done
    row = {"date": (today or date.today()).isoformat(), "event": "strategic_scan",
           "details": "%d signals: %d HIGH, %d MEDIUM, %d LOW, trigger: %s"
                      % (len(good), len(high), len(medium), len(low), trigger)}
    done, said = write("evolution-log-append.sh", stdin=json.dumps(row))
    result["writes"]["evolution_log"] = "appended" if done else "FAILED: " + said
    ok &= done
    return (0 if ok else 1), result


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="strategic-scan-triage.sh",
        description="Sort, cap and split the strategic scan's signals; store LOW in working memory, "
                    "journal the scan, and print the HIGH goal bodies and the MEDIUM scan_context. "
                    "Signals as a JSON list on stdin.")
    ap.add_argument("--trigger", default="cadence", help="the scan_trigger, for the output and journal")
    ap.add_argument("--max", type=int, help="the cap (default: strategic_scan.max_signals_per_scan)")
    ap.add_argument("--dry-run", action="store_true", help="write nothing")
    args = ap.parse_args(argv)
    try:
        signals = json.loads(sys.stdin.read() or "[]")
    except ValueError as e:
        print("strategic-scan-triage: stdin is not JSON: %s" % e, file=sys.stderr)
        return 2
    if not isinstance(signals, list):
        print("strategic-scan-triage: stdin must be a JSON list of signals", file=sys.stderr)
        return 2

    def dry(script, *a, stdin=None):
        return True, "dry run"
    rc, result = triage(signals, args.max or configured_max(), args.trigger,
                        write=dry if args.dry_run else None)
    print(json.dumps(result, indent=1, ensure_ascii=False))
    return rc


if __name__ == "__main__":
    sys.exit(main())
