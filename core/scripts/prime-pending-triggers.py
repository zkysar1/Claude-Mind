#!/usr/bin/env python3
"""/prime Step 5.5b's pending insight triggers, reduced to what the dashboard shows.

/prime ran `insight-trigger-sweep.sh --dry-run --json` and read its whole
summary (filed, stale, out-of-window and overflow details, the conservation
counters) to pick out the `pending` triggers, sort them by severity
(invalidates > constrains > enables > informs) and keep the top 3, each as
{author, target, action, severity, msg_id, age_h}. This script runs the same
dry-run sweep and prints only that list and its count. Ties within a severity
go to the older trigger first.

Read-only: --dry-run never writes. When another sweep holds the run lock the
sweep inspects nothing; the output then says `skipped` with its reason, never an
empty list that reads as "nothing pending".

Usage: prime-pending-triggers.py [--top N] [--sweep-file PATH]
Exit 0 with JSON. A failed sweep prints {"error": ...} and still exits 0,
because a dashboard section must not stop /prime: the caller omits it.
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

SEVERITY_ORDER = {"invalidates": 0, "constrains": 1, "enables": 2, "informs": 3}
FIELDS = ("author", "target", "action", "severity", "msg_id", "age_h")


def run_sweep():
    from _runtime_bash import bash_cmd
    p = subprocess.run(bash_cmd(SCRIPT_DIR / "insight-trigger-sweep.sh", "--dry-run", "--json"),
                       capture_output=True, text=True, timeout=300)
    if p.returncode != 0:
        raise RuntimeError(f"insight-trigger-sweep exit {p.returncode}: {p.stderr.strip()[:200]}")
    return json.loads(p.stdout)


def reduce(summary, top=3):
    if not isinstance(summary, dict):
        return {"error": "sweep printed no JSON object"}
    if summary.get("lock_skipped"):
        return {"skipped": summary.get("reason") or "another sweep run holds the lock",
                "pending_count": None, "pending": []}
    pending = [t for t in summary.get("pending") or [] if isinstance(t, dict)]
    ranked = sorted(pending, key=lambda t: (SEVERITY_ORDER.get(str(t.get("severity")), 9),
                                            -(t.get("age_h") or 0)))
    return {"pending_count": len(pending), "pending": [{k: t.get(k) for k in FIELDS} for t in ranked[:top]]}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--top", type=int, default=3)
    ap.add_argument("--sweep-file", help="read the sweep's JSON from this file instead of running it")
    a = ap.parse_args()
    try:
        summary = json.loads(Path(a.sweep_file).read_text(encoding="utf-8")) if a.sweep_file else run_sweep()
        out = reduce(summary, a.top)
    except Exception as e:  # noqa: BLE001 -- a dashboard section never stops /prime
        out = {"error": str(e)[:300]}
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
