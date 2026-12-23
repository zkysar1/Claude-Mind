#!/usr/bin/env python3
"""Enabling experiences for /reflect-on-self, filtered and counted once.

reflect-on-self Step 3 (enabling strategies) had the model read every
goal_execution experience record (`experience-read.sh --type goal_execution`
returns the whole type-filtered store, hundreds of full records), keep those
whose `temporal_credit` is above 0.1, check there are at least two, and work
out the counts and dates an enabling strategy records. That is a filter and
some arithmetic. This script does it and prints only the records that passed,
so the model reads those and decides what they have in common.

`temporal_credit` is written by `state-update-audit.sh temporal-credit`: when
a goal succeeds, each experience in its `enabled_by` list gains
learning_value * 0.9 ** distance. A record above the threshold is one that
later work credited.

Output (`--json`, else readable text):
  status        "ok", or "unreadable" (experience-read.sh failed or did not
                return a JSON list; the reason is in `error`).
  scanned       goal_execution records read.
  threshold     the cut (default 0.1, strictly greater than).
  enabling      how many passed; `enough` is true at `--min` (default 2) or
                more, the skill's gate.
  first_observed, last_reinforced   earliest and latest `created` among them.
  temporal_credit_total   their summed credit, rounded to 4 places.
  by_category   count and credit per category, largest credit first.
  records       the passing records, highest credit first, cut to `--cap`
                (default 20; 0 keeps all), each with id, goal_id, category,
                created, temporal_credit and summary. `omitted` counts the rest.
  bad_credit    records whose temporal_credit is present but not a number.
                Counted, never treated as 0 or as passing.
Exits 0 on "ok", 2 on "unreadable".
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

THRESHOLD = 0.1
MIN_RECORDS = 2
CAP = 20
KEEP = ("id", "goal_id", "category", "created", "temporal_credit", "summary")


def default_run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=str(PROJECT_ROOT))
    return p.returncode, p.stdout, p.stderr


def _read_cmd():
    from _runtime_bash import bash_cmd
    return bash_cmd("core/scripts/experience-read.sh", "--type", "goal_execution")


def _credit(rec):
    """(value, bad): value is a float or None; bad when present but unusable."""
    if "temporal_credit" not in rec or rec["temporal_credit"] is None:
        return None, False
    v = rec["temporal_credit"]
    if isinstance(v, bool):
        return None, True
    if isinstance(v, (int, float)):
        return float(v), False
    if isinstance(v, str):
        try:
            return float(v), False
        except ValueError:
            return None, True
    return None, True


def summarize(records, threshold=THRESHOLD, min_records=MIN_RECORDS, cap=CAP):
    passing, bad = [], 0
    for rec in records:
        if not isinstance(rec, dict):
            continue
        v, is_bad = _credit(rec)
        if is_bad:
            bad += 1
        if v is not None and v > threshold:
            slim = {k: rec.get(k) for k in KEEP}
            slim["temporal_credit"] = v
            passing.append(slim)
    passing.sort(key=lambda r: (-r["temporal_credit"], str(r.get("created") or "")))
    created = sorted(str(r["created"]) for r in passing if r.get("created"))
    cats = {}
    for r in passing:
        c = cats.setdefault(str(r.get("category") or "(none)"), {"count": 0, "credit": 0.0})
        c["count"] += 1
        c["credit"] += r["temporal_credit"]
    by_category = sorted(
        ({"category": k, "count": v["count"], "credit": round(v["credit"], 4)}
         for k, v in cats.items()),
        key=lambda c: (-c["credit"], c["category"]))
    shown = passing if cap <= 0 else passing[:cap]
    return {
        "scanned": sum(1 for r in records if isinstance(r, dict)),
        "threshold": threshold,
        "enabling": len(passing),
        "enough": len(passing) >= min_records,
        "first_observed": created[0] if created else None,
        "last_reinforced": created[-1] if created else None,
        "temporal_credit_total": round(sum(r["temporal_credit"] for r in passing), 4),
        "by_category": by_category,
        "records": shown,
        "omitted": len(passing) - len(shown),
        "bad_credit": bad,
    }


def collect(threshold=THRESHOLD, min_records=MIN_RECORDS, cap=CAP, run=default_run):
    rc, out, err = run(_read_cmd())
    if rc != 0:
        why = (err or out or "").strip().splitlines()
        return {"status": "unreadable",
                "error": "experience-read.sh rc=%s %s" % (rc, why[-1] if why else "")}
    try:
        data = json.loads(out or "")
    except ValueError:
        return {"status": "unreadable", "error": "experience-read.sh output is not JSON"}
    if not isinstance(data, list):
        return {"status": "unreadable",
                "error": "experience-read.sh returned %s, not a list" % type(data).__name__}
    result = {"status": "ok"}
    result.update(summarize(data, threshold, min_records, cap))
    return result


def render(r):
    if r["status"] != "ok":
        return "enabling-experiences: unreadable (%s)" % r.get("error", "")
    lines = ["enabling-experiences: %d of %d goal_execution record(s) have temporal_credit > %s"
             % (r["enabling"], r["scanned"], r["threshold"])]
    if not r["enough"]:
        lines.append("  fewer than the minimum: no enabling strategy this run")
    if r["enabling"]:
        lines.append("  first_observed %s, last_reinforced %s, temporal_credit_total %s"
                     % (r["first_observed"], r["last_reinforced"], r["temporal_credit_total"]))
        for c in r["by_category"]:
            lines.append("  category %s: %d record(s), credit %s" % (c["category"], c["count"], c["credit"]))
        for rec in r["records"]:
            lines.append("  %s (%s, %s, credit %s): %s" % (
                rec.get("id"), rec.get("goal_id"), rec.get("category"),
                rec["temporal_credit"], rec.get("summary")))
        if r["omitted"]:
            lines.append("  ... %d more (raise --cap to see them)" % r["omitted"])
    if r["bad_credit"]:
        lines.append("  records with a non-numeric temporal_credit: %d (left out)" % r["bad_credit"])
    return "\n".join(lines)


def main(argv=None, run=default_run):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--threshold", type=float, default=THRESHOLD)
    ap.add_argument("--min", type=int, default=MIN_RECORDS, dest="min_records")
    ap.add_argument("--cap", type=int, default=CAP)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    r = collect(a.threshold, a.min_records, a.cap, run)
    print(json.dumps(r, ensure_ascii=False) if a.json else render(r))
    return 0 if r["status"] == "ok" else 2


if __name__ == "__main__":
    sys.exit(main())
