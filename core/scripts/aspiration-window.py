#!/usr/bin/env python3
"""Aspirations completed inside a report window, placed once.

agent-completion-report Phase 2 step 2 had the model read the world and agent
archives and live summaries, look up each live `[COMPLETED]` row the archive
has not received yet, let the archive row win a duplicate id, and place every
completed row against `since` at the granularity of its own stamp. This script
does that and prints one JSON object. The rules and the measurements behind
them are core/config/rationale/completion-report-aspiration-window.md.

Reads, per source (world, then agent): `aspirations-read.sh --archive`,
`--summary`, and `--id <asp-id>` for each live completed row missing from that
source's archive (the archive lags; only the live read sees a recent close).
The archive row is the disposition of record on a duplicate id (rb-8064).
Rows are selected on `status == "completed"`, never on whether `completed_at`
is present (guard-5156).

Placement, against a full-timestamp `since`:
  completed_at with a time  -> compare with since.
  completed_at date-only    -> after the since-day: in; before it: out;
                               on the since-day: placed by
                               intent_satisfaction.claimed_at when that has a
                               time, else BOUNDARY (listed apart).
  no completed_at           -> UNPLACEABLE (counted, not listed by title).
A date-only `since` compares dates exactly, so nothing is BOUNDARY.
With no `since` (a lifetime report) every completed row with a date is `in`;
lifetime TOTALS still come from `aspirations-read.sh --summary`, which folds
the evicted-goal census this enumeration cannot see.

A source that cannot be read is named in `errors` and counts as empty, so the
numbers are a floor. Always exits 0.
"""

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

SOURCES = ("world", "agent")
SUMMARY_COMPLETED = re.compile(r"^(\S+): .* \[COMPLETED\] \(")


def default_run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=str(PROJECT_ROOT))
    return p.returncode, p.stdout, p.stderr


def _bash(*args):
    from _runtime_bash import bash_cmd
    return bash_cmd("core/scripts/aspirations-read.sh", *args)


def _stamp(value):
    """("date", "YYYY-MM-DD"), ("ts", "YYYY-MM-DDTHH:MM:SS") or None.

    A timestamp with a zone or a fraction is turned into naive UTC, the
    framework's posture, so string comparison is time comparison."""
    if not isinstance(value, str) or not value.strip():
        return None
    v = value.strip()
    if len(v) == 10:
        try:
            datetime.strptime(v, "%Y-%m-%d")
        except ValueError:
            return None
        return ("date", v)
    try:
        dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return ("ts", dt.strftime("%Y-%m-%dT%H:%M:%S"))


def place(row, since):
    """(verdict, placed_by) with verdict in in/out/boundary/unplaceable."""
    done = _stamp(row.get("completed_at"))
    if done is None:
        return "unplaceable", None
    if since is None:
        return "in", "completed_at"
    kind, val = done
    skind, sval = since
    if skind == "date":
        return ("in" if val[:10] >= sval else "out"), "completed_at"
    if kind == "ts":
        return ("in" if val >= sval else "out"), "completed_at"
    sday = sval[:10]
    if val != sday:
        return ("in" if val > sday else "out"), "completed_at"
    claim = _stamp((row.get("intent_satisfaction") or {}).get("claimed_at")
                   if isinstance(row.get("intent_satisfaction"), dict) else None)
    if claim and claim[0] == "ts":
        return ("in" if claim[1] >= sval else "out"), "intent_satisfaction.claimed_at"
    return "boundary", None


def _json(rc, out, what, errors):
    if rc != 0:
        errors.append("%s: rc=%s" % (what, rc))
        return None
    try:
        return json.loads(out)
    except ValueError:
        errors.append("%s: reply is not JSON (%d bytes)" % (what, len(out or "")))
        return None


def gather(run, errors):
    """{(source, id): row} for completed rows, archive winning a duplicate."""
    rows = {}
    for src in SOURCES:
        rc, out, _ = run(_bash("--archive", "--source", src))
        archive = _json(rc, out, "%s archive" % src, errors)
        if archive is not None and not isinstance(archive, list):
            errors.append("%s archive: not a list" % src)
            archive = None
        archived_ids = set()
        for a in archive or []:
            if isinstance(a, dict) and a.get("id"):
                archived_ids.add(a["id"])
                if a.get("status") == "completed":
                    rows[(src, a["id"])] = dict(a, _store="archive")
        rc, out, _ = run(_bash("--summary", "--source", src))
        if rc != 0:
            errors.append("%s summary: rc=%s" % (src, rc))
            continue
        for line in (out or "").splitlines():
            m = SUMMARY_COMPLETED.match(line.strip())
            if not m or m.group(1) in archived_ids:
                continue
            rc, body, _ = run(_bash("--id", m.group(1), "--source", src))
            row = _json(rc, body, "%s --id %s" % (src, m.group(1)), errors)
            if isinstance(row, dict) and row.get("status") == "completed":
                rows[(src, m.group(1))] = dict(row, _store="live")
    return rows


def window(since=None, run=None):
    run = run or default_run
    out = {"since": since, "in_window": [], "boundary": [], "counts": {},
           "errors": []}
    s = None
    if since not in (None, "", "null", "none"):
        s = _stamp(since)
        if s is None:
            out["errors"].append("unparseable --since %r: nothing placed" % since)
            return out
        out["since"] = s[1]
    else:
        out["since"] = None
    rows = gather(run, out["errors"])
    counts = {"in": 0, "out": 0, "boundary": 0, "unplaceable": 0}
    for (src, aid), row in sorted(rows.items()):
        verdict, by = place(row, s)
        counts[verdict] += 1
        item = {"id": aid, "source": src, "store": row["_store"],
                "title": row.get("title", ""), "completed_at": row.get("completed_at")}
        if verdict == "in":
            item["placed_by"] = by
            out["in_window"].append(item)
        elif verdict == "boundary":
            out["boundary"].append(item)
    out["counts"] = counts
    out["lifetime"] = s is None
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--since", help="report window start; omit for lifetime")
    a = ap.parse_args(argv)
    try:
        out = window(a.since)
    except Exception as e:  # noqa: BLE001 - fail-open by contract
        out = {"errors": ["aspiration-window failed: %s" % e]}
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
