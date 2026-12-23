#!/usr/bin/env python3
"""The boot report's pipeline and accuracy numbers, computed once.

/boot's status report had the model read every discovered and active
hypothesis record and then work out, by hand, the stage table (count and oldest
per stage), the active-hypothesis rows, what resolves within 48 hours, and the
accuracy figures: overall, last 5, this week, this month, by category, best and
worst, strengths and weaknesses, and confidence calibration. All of that is
counting. This script does the counting and prints one JSON object; the model
renders the tables and keeps the judgement (the readiness gates that need the
tree, blind spots, what to do next).

Records come from pipeline-read.sh --stage <s> for every stage. A hypothesis in
both the live file and the archive is counted once, the archive copy winning,
as compute_meta does. Accuracy counts SCOREABLE outcomes only (CONFIRMED and
CORRECTED); EXPIRED and UNRESOLVABLE are not accuracy outcomes.

Windows ("this week" = the last 7 days, "this month" = the last 30) key on the
writer-stamped `resolved_at`, falling back to the date-only `outcome_date` only
when `resolved_at` is absent (conventions/pipeline.md "Resolution Timestamps").
A record whose `outcome_date` is the window's own start date cannot be placed;
it is counted as `unplaceable` beside the window, never in or out silently.
"Last 5" orders the same way.

Output keys: stages, active, resolving_48h, stale_discovered (formed more than 7
days ago), accuracy (with last_10 and `dropping`, last 5 below last 10, for the
Step 8 alerts), calibration, errors.
A stage that could not be read is listed in `errors` and counts as empty, so
the numbers are a floor, never invented. Always exits 0.
"""

import argparse
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parents[1]
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

STAGES = ("discovered", "active", "measurement-pending", "resolved", "archived")
SCOREABLE = ("CONFIRMED", "CORRECTED")
STRENGTH_PCT = 70.0   # boot Step 5: strengths are categories above 70%
WEAKNESS_PCT = 50.0   # and weaknesses below 50%
TREND_BAND = 10.0     # last-5 within 10 points of overall reads as stable
STALE_DISCOVERED_DAYS = 7  # boot Step 8: discovered records unactioned for 7+ days
CALIBRATION_BAND = 0.10


def default_run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=str(PROJECT_ROOT))
    return p.returncode, p.stdout, p.stderr


def _bash(script, *args):
    from _runtime_bash import bash_cmd
    return bash_cmd("core/scripts/" + script, *args)


def read_stage(stage, run):
    """(records, error) for one stage; [] and the reason on any failure."""
    try:
        rc, so, se = run(_bash("pipeline-read.sh", "--stage", stage))
    except Exception as e:  # noqa: BLE001 - fail-open by contract
        return [], "%s could not run: %s" % (stage, e)
    if rc != 0:
        return [], "%s rc=%s: %s" % (stage, rc, (se or so or "").strip()[:200])
    try:
        data = json.loads(so or "[]")
    except ValueError:
        return [], "%s: output is not JSON" % stage
    if not isinstance(data, list):
        return [], "%s: expected a list, got %s" % (stage, type(data).__name__)
    return [r for r in data if isinstance(r, dict)], None


def _parse_ts(value):
    """A naive-UTC datetime from an ISO stamp or a date, or None."""
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _date_only(value):
    return isinstance(value, str) and len(value) == 10


def _pct(confirmed, total):
    return round(confirmed / total * 100, 1) if total else 0.0


def _tally(records):
    c = sum(1 for r in records if r.get("outcome") == "CONFIRMED")
    return {"confirmed": c, "total": len(records), "pct": _pct(c, len(records))}


def _resolution_key(rec):
    """(datetime, exact) the record resolved at: resolved_at, else outcome_date."""
    ts = _parse_ts(rec.get("resolved_at"))
    if ts is not None:
        return ts, True
    od = rec.get("outcome_date")
    ts = _parse_ts(od)
    if ts is not None:
        return ts, not _date_only(od)
    return None, False


def window(scored, since):
    """Tally of scoreable records resolved in [since, now), with the ones that
    cannot be placed (date-only on since's own day) and the undated ones."""
    inside, unplaceable, undated = [], 0, 0
    for r in scored:
        ts, exact = _resolution_key(r)
        if ts is None:
            undated += 1
        elif not exact and ts.date() == since.date():
            unplaceable += 1
        elif (ts >= since) if exact else (ts.date() > since.date()):
            inside.append(r)
    out = _tally(inside)
    out["unplaceable"] = unplaceable
    out["undated"] = undated
    return out


def _confidence(rec):
    c = rec.get("confidence")
    if isinstance(c, bool) or not isinstance(c, (int, float)):
        return None
    return float(c)


def unique_records(records_by_stage):
    """{id: record}, each hypothesis once; the archive copy wins (compute_meta).
    Also used by cross-session-scan.py, so both count the same population."""
    by_id = {}
    for stage in ("resolved", "measurement-pending", "active", "discovered"):
        for r in records_by_stage.get(stage, []):
            if r.get("id") is not None:
                by_id.setdefault(r["id"], r)
    for r in records_by_stage.get("archived", []):  # the archive copy wins
        if r.get("id") is not None:
            by_id[r["id"]] = r
    return by_id


def build(records_by_stage, now):
    by_id = unique_records(records_by_stage)

    stages = {}
    for stage in STAGES:
        recs = records_by_stage.get(stage, [])
        dates = sorted(str(r["formed_date"]) for r in recs if r.get("formed_date"))
        stages[stage] = {"count": len(recs), "oldest": dates[0] if dates else None}

    active = []
    horizon = now + timedelta(hours=48)
    resolving = []
    for r in records_by_stage.get("active", []):
        row = {k: r.get(k) for k in ("id", "title", "position", "confidence", "type",
                                     "category", "resolves_by")}
        active.append(row)
        rb = _parse_ts(r.get("resolves_by"))
        if rb is None:
            continue
        # a date-only resolves_by runs to the end of that day
        ends = rb + timedelta(days=1) if _date_only(r.get("resolves_by")) else rb
        if now <= ends and rb <= horizon:
            resolving.append(r.get("id"))
    active.sort(key=lambda x: (str(x.get("resolves_by") or "9999"), str(x.get("id"))))

    stale_cut = (now - timedelta(days=STALE_DISCOVERED_DAYS)).date()
    stale_discovered = sorted(
        r.get("id") for r in records_by_stage.get("discovered", [])
        if _parse_ts(r.get("formed_date")) is not None
        and _parse_ts(r.get("formed_date")).date() < stale_cut)

    scored = [r for r in by_id.values() if r.get("outcome") in SCOREABLE]
    ordered = sorted(scored, key=lambda r: (_resolution_key(r)[0] or datetime.min, str(r.get("id"))))
    overall = _tally(scored)
    last5 = _tally(ordered[-5:])
    last10 = _tally(ordered[-10:])
    if not scored:
        trend = None
    elif last5["pct"] - overall["pct"] > TREND_BAND:
        trend = "improving"
    elif overall["pct"] - last5["pct"] > TREND_BAND:
        trend = "declining"
    else:
        trend = "stable"

    cats = {}
    for r in scored:
        cats.setdefault(r.get("category") or "(none)", []).append(r)
    by_category = [dict(category=k, **_tally(v)) for k, v in cats.items()]
    by_category.sort(key=lambda x: (-x["pct"], -x["total"], x["category"]))

    confs = [c for c in (_confidence(r) for r in scored) if c is not None]
    if confs:
        mean_conf = round(sum(confs) / len(confs), 3)
        hit = round(sum(1 for r in scored if r.get("outcome") == "CONFIRMED"
                        and _confidence(r) is not None) / len(confs), 3)
        gap = round(mean_conf - hit, 3)
        verdict = ("well-calibrated" if abs(gap) <= CALIBRATION_BAND
                   else "overconfident" if gap > 0 else "underconfident")
        calibration = {"mean_confidence": mean_conf, "hit_rate": hit, "gap": gap,
                       "verdict": verdict, "n": len(confs)}
    else:
        calibration = {"verdict": None, "n": 0}

    accuracy = {
        "overall": overall,
        "last_5": last5,
        "last_10": last10,
        "dropping": bool(len(scored) >= 10 and last5["pct"] < last10["pct"]),
        "trend": trend,
        "this_week": window(scored, now - timedelta(days=7)),
        "this_month": window(scored, now - timedelta(days=30)),
        "by_category": by_category,
        "best": by_category[0]["category"] if by_category else None,
        "worst": by_category[-1]["category"] if by_category else None,
        "strengths": [c["category"] for c in by_category if c["pct"] > STRENGTH_PCT],
        "weaknesses": [c["category"] for c in by_category if c["pct"] < WEAKNESS_PCT],
        "not_scoreable": sum(1 for r in by_id.values()
                             if r.get("outcome") and r.get("outcome") not in SCOREABLE),
    }
    return {"stages": stages, "active": active, "resolving_48h": resolving,
            "stale_discovered": stale_discovered,
            "accuracy": accuracy, "calibration": calibration}


def dashboard(run=default_run, now=None):
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    records, errors = {}, []
    for stage in STAGES:
        recs, err = read_stage(stage, run)
        records[stage] = recs
        if err:
            errors.append(err)
    out = build(records, now)
    out["errors"] = errors
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.parse_args(argv)
    try:
        out = dashboard()
    except Exception as e:  # noqa: BLE001 - fail-open by contract
        out = {"errors": ["pipeline-dashboard failed: %s" % e]}
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
