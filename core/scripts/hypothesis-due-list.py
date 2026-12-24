#!/usr/bin/env python3
"""hypothesis-due-list — the mechanical half of /review-hypotheses Mode 1 Steps 1 and 2.0.

Mode 1 had the model read the active and measurement-pending stages, drop micro
records, sort the rest, count a three-line census by hand (g-115-13478), and
then work out each record's resolution threshold and compare it with the
current time before checking it. That is counting and date arithmetic over the
whole active pool. This command does it, read-only, and leaves every
resolution judgement to the model.

Per record (horizon micro is dropped and counted):
  session horizon, resolves_by "session_end"  -> always due
  session horizon, resolves_by a date          -> threshold = resolves_by
  short / long / unset                         -> threshold = resolves_no_earlier_than,
                                                  else end_date (or source_data.end_date) + 12 h,
                                                  else none (due)
A record is due unless its threshold falls on a LATER CALENDAR DAY than today:
date-granular, the same boundary hypothesis-discovered-overdue-sweep's
classify_eligible uses for resolves_no_earlier_than (guard-2073), in place of
the old full-precision compare in Eastern time.

Census (computed from this read, never carried from a prior pass):
  active_total      every record kept after the micro filter
  arrived           the candidate set: every record the time filter keeps (its
                    threshold, resolves_no_earlier_than first, is today or earlier, or it has none)
  past_resolves_by  resolve.md's SHARED PREDICATE: date.fromisoformat(str(rb)[:10]) < today
A record is also flagged resolving_soon when resolves_by is within 48 hours.

Usage: hypothesis-due-list.sh [--hypothesis <id>] [--today YYYY-MM-DD] [--json]
--hypothesis keeps only that record and bypasses the time filter.
Exit 0 answered; 2 the pipeline file is missing, unreadable or holds no record
(never read as "nothing due", guard-2298). A blank file whose stored counts
(pipeline-meta.json) hold none at the live stages either is no failed read: nothing has
been formed there yet, and the list answers zero.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

STAGES = ("active", "measurement-pending")
LIVE_STAGES = STAGES + ("discovered", "resolved")  # what pipeline.jsonl holds; the rest is archived



def _parse_iso(s):
    """ISO date or datetime, None on failure (the 'session_end' sentinel too). The same
    parse as hypothesis-discovered-overdue-sweep._parse_iso, which cannot be imported
    here: importing it loads pipeline.py, which needs a configured world even for --help."""
    if not s or not isinstance(s, str):
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "")[:19])
    except (ValueError, TypeError):
        return None


class Unreadable(Exception):
    pass


def none_formed_yet(path):
    """True where the counts the daemon stored beside `path` at its last write hold no
    record at a live stage. Absent or unreadable counts prove nothing: False."""
    try:
        counts = json.loads((path.parent / "pipeline-meta.json").read_text(encoding="utf-8"))["stage_counts"]
        return not any(counts[s] for s in LIVE_STAGES)
    except (OSError, ValueError, KeyError, TypeError):
        return False


def read_records(path=None):
    """Every record in the live pipeline file; Unreadable when it is missing,
    unreadable, or empty while the stored counts do not say so too."""
    if path is None:
        import _paths
        if not _paths.WORLD_DIR:
            raise Unreadable("the world directory is not configured")
        path = Path(_paths.WORLD_DIR) / "pipeline.jsonl"
    path = Path(path)
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as e:
        raise Unreadable(f"cannot read {path}: {e}")
    out = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            out.append(rec)
    if not out and (any(line.strip() for line in lines) or not none_formed_yet(path)):
        raise Unreadable(f"{path} holds no record ({len(lines)} lines)")
    return out


def threshold(rec):
    """(threshold datetime or None, always_due)."""
    if (rec.get("horizon") or "") == "session":
        if rec.get("resolves_by") == "session_end":
            return None, True
        return _parse_iso(rec.get("resolves_by")), False
    rne = _parse_iso(rec.get("resolves_no_earlier_than"))
    if rne is not None:
        return rne, False
    end = rec.get("end_date") or (rec.get("source_data") or {}).get("end_date")
    end = _parse_iso(end)
    if end is not None:
        return end + timedelta(hours=12), False
    return None, False


def resolves_by_date(rec):
    """resolves_by truncated to its date, whatever its form; None when it is missing
    or does not parse. The one parse behind past_resolves_by; hypothesis-resolve-move.py
    --expire also uses it, to refuse a deadline it cannot read instead of keeping it."""
    rb = rec.get("resolves_by")
    try:
        return date.fromisoformat(str(rb)[:10])
    except (TypeError, ValueError):
        return None


def past_resolves_by(rec, today):
    """resolve.md's SHARED PREDICATE: any form, truncated to its date, strictly before today.

    hypothesis-resolve-move.py --expire imports this function, so the due list's
    PAST_RESOLVES_BY flag and the expiry write apply one rule. The note below moved
    here word for word from resolve.md Step 2.6a (LLM-reduction item 438):

    ── "resolves_by has passed" — THE SHARED PREDICATE (Step 2.6a AND Step 4.0) ──
    A resolves_by denotes the END of its day WHATEVER ITS FORM. Truncate to
    date and compare strictly — one rule, no branch on string length:
        ANY form -> passed IFF date.fromisoformat(str(rb)[:10]) < today
    DO NOT branch to a full-precision datetime compare for datetime-form
    values. That is what this block said until 2026-08-12, and it contradicted
    BOTH the shipped authority and its own line below ("it decides the same way
    for both the date-only and datetime forms"). A datetime form is not licence
    to compare at full precision: `2026-08-12T00:00:00` is a DATE carrying a
    midnight component, so a full-precision compare reads it as passed from
    00:00:01 and expires it ~a day early — the exact defect the paragraph below
    warns about, surviving on the one branch the earlier fix did not cover.
    A midnight deadline would also give the record ZERO time on its own due
    date, which is a serialization artifact, never an author's intent.
    Measured 2026-08-12 (bravo, uname -r 6.8.0-137-generic):
    of 7 live active expiry candidates, 2 carried `2026-08-12T00:00:00` and sat
    simultaneously in the "must NOT expire" set and the expiry set — the
    two-branch rule would have destroyed both while the shipped authority
    correctly left them. Also note the sibling eligibility gate truncates too,
    so under the two-branch rule one record is "resolvable today" and "expired
    since midnight" at once — the two ends of one cadence disagreeing.
    Do NOT feed a date-only value to a naive datetime parse. `2026-07-31` parses
    to midnight, so "compare to current_time" makes a deadline that has ~24h left
    read as already-passed from 00:00:01 onward — expiring the record up to a full
    day EARLY. Expiry is ONE-WAY and destructive: EXPIRED moves to `archived`,
    which compute_meta excludes from accuracy stats and Mode 2 (`--unreflected`)
    never reflects on, so the record is gone from the learning signal permanently.
    Measured 2026-07-31 (bravo): 221 of 236 live non-terminal records
    (93.6%) carry a date-only resolves_by, and the naive reading would have
    expired 6 of them ~22h early in a single pass (2 measurement-pending, 4
    active). This is not a rounding nicety — it is the default shape of the store.
    THIS IS A DOCS-VS-IMPL DRIFT, NOT A NEW RULE — the shipped code already does
    it correctly and only this pseudocode disagreed. `pipeline_write.
    _is_stale_unactivated` expires on STRICT `rb < today` at DATE granularity,
    pinned by core/scripts/tests/test_archive_sweep_stale_expiry.py, whose
    LEAVE_CASES carry `("due_today_not_past", resolves_by=TODAY_STR)` asserting
    is False — a deadline of today is explicitly NOT past. Prefer that script as
    the authority over any measurement quoted here; it is verifiable by one test
    run, and it decides the same way for both the date-only and datetime forms.
    The eligibility gate agrees and is generous in the same direction:
    cadence_signals._resolvable_hypotheses_present uses
    `date.fromisoformat(str(rb)[:10]) <= today`, so a record becomes RESOLVABLE on
    its deadline date. Under the naive parse the same record would be
    simultaneously "resolvable today" and "expired since midnight" — the two ends
    of one cadence disagreeing, in the direction that destroys the record.
    """
    rb = resolves_by_date(rec)
    return rb is not None and rb < today


def resolving_soon(rec, now):
    rb = _parse_iso(rec.get("resolves_by"))
    return rb is not None and now <= rb <= now + timedelta(hours=48)


def _sort_key(rec):
    def k(v):
        d = _parse_iso(v)
        return d.isoformat() if d else "9999"
    return (k(rec.get("resolves_no_earlier_than")), k(rec.get("end_date")), str(rec.get("id") or ""))


def due_list(records, today, now=None, hypothesis=None):
    now = now or datetime.combine(today, datetime.min.time())
    pool = [r for r in records if r.get("stage") in STAGES]
    micro = [r for r in pool if r.get("horizon") == "micro"]
    kept = sorted((r for r in pool if r.get("horizon") != "micro"), key=_sort_key)
    due, skipped = [], []
    for r in kept:
        th, always = threshold(r)
        row = {"id": r.get("id"), "stage": r.get("stage"), "horizon": r.get("horizon"),
               "threshold": th.isoformat() if th else ("session_end" if always else None),
               "past_resolves_by": past_resolves_by(r, today),
               "resolving_soon": resolving_soon(r, now)}
        (skipped if (not always and th is not None and th.date() > today) else due).append(row)
    census = {"active_total": len(kept), "arrived": len(due),
              "past_resolves_by": sum(1 for r in kept if past_resolves_by(r, today))}
    if hypothesis:
        due = [r for r in due + skipped if r["id"] == hypothesis]
        skipped = []
    return {"census": census, "dropped_micro": len(micro), "due": due, "skipped_not_due": skipped}


def render(res):
    c = res["census"]
    lines = [f"active total: {c['active_total']}",
             f"resolves_no_earlier_than arrived: {c['arrived']}",
             f"past resolves_by: {c['past_resolves_by']}"]
    if res["dropped_micro"]:
        lines.append(f"dropped micro: {res['dropped_micro']}")
    for r in res["due"]:
        flags = "".join([" PAST_RESOLVES_BY" if r["past_resolves_by"] else "",
                         " RESOLVING_SOON" if r["resolving_soon"] else ""])
        lines.append(f"due {r['id']} [{r['stage']}, {r['horizon']}] threshold={r['threshold']}{flags}")
    lines.append(f"skipped_not_due: {len(res['skipped_not_due'])}")
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="hypothesis-due-list.sh",
        description="Build /review-hypotheses Mode 1's due list: active + measurement-pending, micro "
                    "dropped, the three-line census, and the date-granular resolution time filter. "
                    "Read-only.")
    ap.add_argument("--hypothesis", help="keep only this record and bypass the time filter")
    ap.add_argument("--today", help="YYYY-MM-DD (default: today, naive UTC)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        today = date.fromisoformat(args.today) if args.today else date.today()
    except ValueError:
        print("hypothesis-due-list: --today must be YYYY-MM-DD", file=sys.stderr)
        return 2
    now = datetime.now() if not args.today else datetime.combine(today, datetime.min.time())
    try:
        records = read_records()
    except Unreadable as e:
        print(json.dumps({"error": str(e)}) if args.json else f"hypothesis-due-list: {e}")
        return 2
    res = due_list(records, today, now, args.hypothesis)
    print(json.dumps(res, indent=1) if args.json else render(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
