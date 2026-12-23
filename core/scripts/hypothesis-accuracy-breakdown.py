#!/usr/bin/env python3
"""The /review-hypotheses accuracy report's Step 2 block, built from the deduped corpus.

THE QUESTION. "How accurate were the hypotheses, per category, type, depth, horizon and
confidence band, and over how many records?" Mode 3 of /review-hypotheses
(core/config/review-hypotheses-modes/accuracy-report.md) had the model read
`pipeline-read.sh --stage resolved` and `--stage archived` (the archived arm alone is
megabytes) and hand-build every bucket of its Step 2 YAML. That is a group-by over a
store the model cannot hold, and a line-union of the two reads double counts every
archived record written again after archival (guard-3523).

WHAT THIS REUSES. The union, its LIVE-WINS precedence and the positive controls belong
to `hypothesis_corpus.py` (which takes the union from `hypothesis-capitalization.py`) and
are imported from it, never re-derived: one precedence rule, one accuracy denominator.
This module adds only the Step 2 group-bys.

THE POPULATION. Scoreable means outcome CONFIRMED or CORRECTED, over the WHOLE deduped
union, the same denominator `pipeline-read.sh --accuracy` uses, so `scoreable_total`
reconciles with `meta_cross_check_pct`'s source. The split says which stage each
scoreable record's winning copy sits in (resolved, archived, any other), so a dropped
archive is visible. `excluded_non_scoreable` counts resolved/archived records whose
outcome is EXPIRED, UNRESOLVABLE or null, which are in neither term.

EVERY FIGURE CARRIES ITS DENOMINATOR. A bucket prints `confirmed/total = pct`, never a
bare percentage (`85.7%` reads the same over 7 records as over 84). Every axis prints
`field present n/N`, so a field the records do not carry shows as absent instead of
reading as "0 of every value": `evaluation_method`, which the Step 2 template names, is
written by no code path and is not in `_pipeline_fields.py`.

  calibration_error / error = predicted confidence - actual rate (positive = overconfident)
  trend    two counted windows (last N, previous N) over scoreable records ordered by
           outcome_date; undated records are excluded and counted
  streaks  runs of one outcome over the same order

EXIT CODES
  0  breakdown issued (a corpus with no scoreable record is a result, printed as 0)
  2  usage, an unreadable or missing store, or the independent count could not be taken
  4  INVALID RUN: a corpus control failed (nothing on stdout)
A traceback exits 1. Nothing is printed on stdout unless the exit is 0: a breakdown
printed over a failed read reads exactly like a valid one.

WHAT IT DOES NOT DO. It reads; it writes nothing. It does not judge whether a difference
is significant, label a trend good or bad, test Step 3's hypotheses, write meta (Step 4)
or recommend anything (Step 5). Those stay with the model.
"""
from __future__ import annotations

import argparse
import collections
import datetime
import importlib.util
import json
import math
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

EXIT_OK, EXIT_USAGE, EXIT_INVALID = 0, 2, 4

SCOREABLE = ("CONFIRMED", "CORRECTED")
SPLIT_STAGES = ("resolved", "archived")
NO_VALUE = "(none)"

# (Step 2 key, record field). by_category also carries confidence_avg and calibration_error.
AXES = (
    ("by_category", "category"),
    ("by_hypothesis_type", "type"),
    ("by_evaluation_method", "evaluation_method"),
    ("by_research_depth", "depth"),
    ("by_time_horizon", "horizon"),
)
BINS = (("50-59%", 50, 59), ("60-69%", 60, 69), ("70-79%", 70, 79),
        ("80-89%", 80, 89), ("90-100%", 90, 100))
DEFAULT_WINDOW = 10
DEFAULT_MAX_SOURCES = 20


def corpus_module():
    """hypothesis_corpus.py, the owner of the union and its controls."""
    mod = sys.modules.get("hypothesis_corpus")
    if mod is None:
        spec = importlib.util.spec_from_file_location("hypothesis_corpus", SCRIPT_DIR / "hypothesis_corpus.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules["hypothesis_corpus"] = mod
        spec.loader.exec_module(mod)
    return mod


# --------------------------------------------------------------------------
# Group-bys
# --------------------------------------------------------------------------

def _pct(num, den):
    return round(100.0 * num / den, 1) if den else None


def _present(value):
    return value is not None and value != "" and value != [] and value != {}


def _key(value):
    return value if isinstance(value, str) else json.dumps(value, sort_keys=True)


def _confidence(rec):
    """A numeric confidence in [0, 1], else None (bools and strings are not confidences)."""
    c = rec.get("confidence")
    if isinstance(c, bool) or not isinstance(c, (int, float)):
        return None
    return float(c)


def bucket(rows):
    confirmed = sum(1 for r in rows if r.get("outcome") == "CONFIRMED")
    return {"total": len(rows), "confirmed": confirmed, "corrected": len(rows) - confirmed,
            "accuracy_pct": _pct(confirmed, len(rows))}


def _confidence_terms(rows, out):
    confs = [c for c in (_confidence(r) for r in rows) if c is not None and 0.0 <= c <= 1.0]
    out["confidence_n"] = len(confs)
    if confs and rows:
        avg = sum(confs) / len(confs)
        out["confidence_avg"] = round(avg, 3)
        out["calibration_error"] = round(avg - out["confirmed"] / len(rows), 3)
    else:
        out["confidence_avg"] = out["calibration_error"] = None
    return out


def axis(rows, field, with_confidence=False):
    groups = collections.defaultdict(list)
    for rec in rows:
        if _present(rec.get(field)):
            groups[_key(rec[field])].append(rec)
    present = sum(len(g) for g in groups.values())
    buckets = {}
    for name in sorted(groups, key=lambda k: (-len(groups[k]), k)):
        b = bucket(groups[name])
        buckets[name] = _confidence_terms(groups[name], b) if with_confidence else b
    return {"field": field, "present": present, "of": len(rows), "buckets": buckets}


def _percent_point(c):
    # round first so 0.29 * 100 = 28.999... still lands in its own bin's arithmetic
    return math.floor(round(c * 100, 6))


def calibration(rows):
    numeric = [(r, _confidence(r)) for r in rows]
    numeric = [(r, c) for r, c in numeric if c is not None]
    in_range = [(r, c) for r, c in numeric if 0.0 <= c <= 1.0]
    bins = {}
    for label, lo, hi in BINS:
        members = [(r, c) for r, c in in_range if lo <= _percent_point(c) <= hi]
        b = bucket([r for r, _ in members])
        b["predicted"] = round(sum(c for _, c in members) / len(members), 3) if members else None
        b["error"] = (round(b["predicted"] - b["confirmed"] / b["total"], 3) if members else None)
        bins[label] = b
    below = [r for r, c in in_range if _percent_point(c) < BINS[0][1]]
    return {"present": len(numeric), "of": len(rows), "bins": bins,
            "below_50": bucket(below), "out_of_range": len(numeric) - len(in_range)}


def source_reliability(rows):
    tally = collections.defaultdict(lambda: [0, 0])
    carriers = unnamed = 0
    for rec in rows:
        sv = rec.get("source_validation")
        sources = sv.get("sources") if isinstance(sv, dict) else None
        if not isinstance(sources, list) or not sources:
            continue
        carriers += 1
        seen = set()
        for src in sources:
            sid = src.get("source_id") if isinstance(src, dict) else None
            if not isinstance(sid, str) or not sid:
                unnamed += 1
                continue
            if sid in seen:  # one record counts a source once
                continue
            seen.add(sid)
            tally[sid][0] += 1
            tally[sid][1] += rec.get("outcome") == "CONFIRMED"
    listed = [{"source": sid, "times_used": used, "led_to_confirmed": conf,
               "reliability": round(conf / used, 3)}
              for sid, (used, conf) in tally.items()]
    listed.sort(key=lambda s: (-s["times_used"], s["source"]))
    return {"present": carriers, "of": len(rows), "unnamed_entries": unnamed, "sources": listed}


def dated_order(rows):
    dated = [r for r in rows if _present(r.get("outcome_date"))]
    dated.sort(key=lambda r: (str(r["outcome_date"]), str(r.get("id"))))
    return dated, len(rows) - len(dated)


def trend(dated, undated, window):
    last, previous = dated[-window:], dated[-2 * window:-window]
    lb, pb = bucket(last), bucket(previous)
    if lb["total"] and pb["total"]:
        diff = lb["confirmed"] / lb["total"] - pb["confirmed"] / pb["total"]
        direction = "up" if diff > 0 else "down" if diff < 0 else "flat"
    else:
        direction = "n/a"
    return {"window": window, "last": lb, "previous": pb, "direction": direction,
            "dated": len(dated), "undated_excluded": undated}


def streaks(dated):
    longest = {o: 0 for o in SCOREABLE}
    run_outcome, run = None, 0
    for rec in dated:
        outcome = rec.get("outcome")
        run = run + 1 if outcome == run_outcome else 1
        run_outcome = outcome
        longest[outcome] = max(longest[outcome], run)
    return {"current": {"outcome": run_outcome, "length": run},
            "longest_confirmed": longest["CONFIRMED"], "longest_corrected": longest["CORRECTED"],
            "over_dated": len(dated)}


def population(records, scoreable, independent, now):
    stage_of = collections.Counter(r.get("stage") for r in scoreable)
    from_resolved, from_archived = stage_of.get("resolved", 0), stage_of.get("archived", 0)
    excluded = collections.Counter(
        r.get("outcome") if isinstance(r.get("outcome"), str) and r.get("outcome") else NO_VALUE
        for r in records.values()
        if r.get("stage") in SPLIT_STAGES and r.get("outcome") not in SCOREABLE)
    acc = (independent or {}).get("accuracy") or {}
    return {
        "scoreable_total": len(scoreable),
        "from_resolved": from_resolved,
        "from_archived": from_archived,
        "from_other_stages": len(scoreable) - from_resolved - from_archived,
        "archived_share_pct": _pct(from_archived, len(scoreable)),
        "excluded_non_scoreable": sum(excluded.values()),
        "excluded_by_outcome": {o: excluded[o] for o in sorted(excluded, key=lambda k: (-excluded[k], k))},
        "measured_at": now,
        "meta_cross_check_pct": acc.get("accuracy_pct") if independent is not None else None,
    }


def breakdown(records, independent=None, window=DEFAULT_WINDOW, now=None):
    """The Step 2 block over an id -> record mapping (the deduped corpus)."""
    now = now or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M UTC")
    scoreable = [records[rid] for rid in sorted(records) if records[rid].get("outcome") in SCOREABLE]
    dated, undated = dated_order(scoreable)
    overall = bucket(scoreable)
    overall["trend"] = trend(dated, undated, window)
    out = {"population": population(records, scoreable, independent, now), "overall": overall}
    for key, field in AXES:
        out[key] = axis(scoreable, field, with_confidence=(key == "by_category"))
    out["confidence_calibration"] = calibration(scoreable)
    out["source_reliability"] = source_reliability(scoreable)
    out["streaks"] = streaks(dated)
    return out


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def _rate(b):
    return f"{b['confirmed']}/{b['total']} = " + ("n/a" if b["accuracy_pct"] is None else f"{b['accuracy_pct']}%")


def _num(v):
    return "n/a" if v is None else f"{v}"


def _signed(v):
    return "n/a" if v is None else f"{v:+.3f}"


def _presence(a, what):
    n, of = a["present"], a["of"]
    if of and n == 0:
        return f"# {what} present 0/{of} -- absent from every scoreable record; no breakdown"
    return f"# {what} present {n}/{of}"


def render(report, controls, max_sources):
    p, o, t = report["population"], report["overall"], report["overall"]["trend"]
    excl = ", ".join(f"{k} {v}" for k, v in p["excluded_by_outcome"].items()) or "none"
    lines = [
        "accuracy:   # hypothesis-accuracy-breakdown.sh: deduped union, live wins; every bucket is confirmed/total = pct",
        "  population:",
        f"    scoreable_total: {p['scoreable_total']}   # CONFIRMED + CORRECTED across the whole union",
        f"    from_resolved: {p['from_resolved']}",
        f"    from_archived: {p['from_archived']}",
        f"    from_other_stages: {p['from_other_stages']}",
        f"    archived_share_pct: {_num(p['archived_share_pct'])}",
        f"    excluded_non_scoreable: {p['excluded_non_scoreable']}   # resolved/archived stages: {excl}",
        f"    measured_at: \"{p['measured_at']}\"",
        f"    meta_cross_check_pct: {_num(p['meta_cross_check_pct'])}   # pipeline-read.sh --accuracy",
        "  controls: " + ", ".join(f"{c['name']} {c['status']}" for c in controls),
        "  overall:",
        f"    total: {o['total']}",
        f"    confirmed: {o['confirmed']}",
        f"    corrected: {o['corrected']}",
        f"    accuracy: {_rate(o)}",
        f"    trend: last {t['window']} {_rate(t['last'])} | previous {t['window']} {_rate(t['previous'])} | "
        f"{t['direction']}   # outcome_date order over {t['dated']} dated; {t['undated_excluded']} undated excluded",
    ]
    for key, field in AXES:
        a = report[key]
        lines.append(f"  {key}:   {_presence(a, 'field ' + field)}")
        for name, b in a["buckets"].items():
            row = f"    {name}: {_rate(b)}"
            if key == "by_category":
                row += (f" | confidence_avg {_num(b['confidence_avg'])} ({b['confidence_n']}/{b['total']})"
                        f" | calibration_error {_signed(b['calibration_error'])}")
            lines.append(row)
    cal = report["confidence_calibration"]
    lines.append(f"  confidence_calibration:   {_presence(cal, 'numeric confidence')}; "
                 "error = predicted - actual")
    lines.append("    bins:")
    for label, b in cal["bins"].items():
        lines.append(f"      \"{label}\": predicted {_num(b['predicted'])} | actual {_rate(b)} | "
                     f"count {b['total']} | error {_signed(b['error'])}")
    lines.append(f"    below_50%: {_rate(cal['below_50'])} | out_of_range: {cal['out_of_range']}")
    src = report["source_reliability"]
    lines.append(f"  source_reliability:   {_presence(src, 'source_validation.sources')}; "
                 f"{src['unnamed_entries']} entries without source_id")
    for s in src["sources"][:max_sources]:
        lines.append(f"    - source: \"{s['source']}\" | times_used {s['times_used']} | "
                     f"led_to_confirmed {s['led_to_confirmed']} | reliability {s['reliability']}")
    if len(src["sources"]) > max_sources:
        lines.append(f"    # ... {len(src['sources']) - max_sources} more source(s); --json lists all")
    st = report["streaks"]
    lines += [f"  streaks:   # outcome_date order over {st['over_dated']} dated records",
              f"    current: {st['current']['length']} {st['current']['outcome'] or ''}".rstrip(),
              f"    longest_confirmed: {st['longest_confirmed']}",
              f"    longest_corrected: {st['longest_corrected']}"]
    return lines


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

def build_parser():
    ap = argparse.ArgumentParser(
        prog="hypothesis-accuracy-breakdown.sh",
        description="The /review-hypotheses accuracy report's Step 2 block over the deduped "
                    "hypothesis corpus (live store + archive, id-keyed, LIVE wins). Read-only.")
    ap.add_argument("--json", action="store_true", help="emit the block and the controls as JSON")
    ap.add_argument("--last", type=int, default=DEFAULT_WINDOW,
                    help=f"trend window size (default {DEFAULT_WINDOW}: last N vs previous N)")
    ap.add_argument("--max-sources", type=int, default=DEFAULT_MAX_SOURCES,
                    help=f"sources printed (default {DEFAULT_MAX_SOURCES}); --json holds all")
    ap.add_argument("--no-reconcile", action="store_true",
                    help="skip the corpus reconcile controls; meta_cross_check_pct prints n/a")
    ap.add_argument("--world-dir", default=None, help="override WORLD_DIR (tests)")
    ap.add_argument("--reconcile-json", default=None,
                    help='test seam: {"accuracy": {...}, "counts": {...}} instead of the daemon')
    return ap


def run(args, loader=None, counter=None):
    """(report, controls, failed). loader/counter are test seams for the store read and
    the independent count; both default to hypothesis_corpus's own."""
    hcorp = corpus_module()
    if args.last < 1 or args.max_sources < 0:
        raise hcorp.Unavailable("--last must be >= 1 and --max-sources >= 0")
    hc = hcorp.capitalization()
    try:
        records, diag = (loader or hc.load_corpus)(args.world_dir)
    except OSError as exc:
        raise hcorp.Unavailable(f"a pipeline store could not be read: {exc}")
    if diag.get("missing"):
        raise hcorp.Unavailable("pipeline store(s) not read: " + ", ".join(diag["missing"]) +
                                " -- the denominator would be incomplete")
    independent = None if args.no_reconcile else (counter or hcorp.independent_counts)(args.reconcile_json)
    controls = hcorp.whole_union_controls(hc, records, diag, independent)
    failed = [c for c in controls if c["status"] == "FAIL"]
    if failed:
        return None, controls, failed
    return breakdown(records, independent, args.last), controls, []


def main(argv=None, loader=None, counter=None):
    args = build_parser().parse_args(argv)
    hcorp = corpus_module()
    try:
        report, controls, failed = run(args, loader, counter)
    except hcorp.Unavailable as exc:
        print(f"[hypothesis-accuracy-breakdown] ERROR: {exc}", file=sys.stderr)
        return EXIT_USAGE
    if failed:
        print("[hypothesis-accuracy-breakdown] INVALID RUN -- no breakdown issued. Failed control(s):",
              file=sys.stderr)
        for ctl in failed:
            print(f"  {ctl['name']}: {ctl['detail']}", file=sys.stderr)
        return EXIT_INVALID
    if args.json:
        print(json.dumps({"accuracy": report, "controls": controls}, indent=2, ensure_ascii=False))
    else:
        print("\n".join(render(report, controls, args.max_sources)))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
