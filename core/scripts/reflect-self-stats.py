#!/usr/bin/env python3
"""reflect-self-stats.py — the arithmetic half of /reflect-on-self.

Two parts of the skill are counting, not judgment. They move here; the model
reads the result and decides what it means.

  calibration
      Calibration mode Steps 1 and 2. Reads the FULL scoreable population:
      `pipeline-read.sh --stage resolved` and `pipeline-read.sh --stage
      archived`, unioned by id (archive copy wins, as the meta does),
      CONFIRMED and CORRECTED only. A resolved-only read is a survivorship
      filter (g-115-5100). It then:
        - bins by stated confidence: <50% (with its 40-49% slice), 50-59,
          60-69, 70-79, 80-89 and 90-100;
        - for each bin, gives expected accuracy (the midpoint; the mean
          stated confidence for the open <50% band and its slice), actual
          accuracy, calibration error and the hypothesis-type axis;
        - gives an accuracy table per category;
        - gives mean stated confidence against accuracy over the records
          that carry a confidence (bias = the difference, as a fraction;
          positive = overconfident), and the Brier score with its six-bin
          reliability and resolution terms and the skill score against
          the base rate;
        - cross-checks overall accuracy against
          `pipeline-read.sh --meta`.accuracy.accuracy_pct.
      A disagreement over 0.1 points means the population is wrong: the
      script exits 1 with both figures. It writes nothing. The stored
      `confidence_calibration_bias` is a dated narrative with an action
      line, so composing it, and deciding whether the numbers move it,
      stays with the model (Step 4).

  patterns [--min-n N] [--max-ids N]
      Extract Patterns Steps 1 and 2. Reads the same union as calibration
      (archive copy wins), every outcome kept, and groups it on six axes:
      category; confidence band, depth, time horizon and hypothesis type,
      each keyed exactly as `pipeline.compute_meta` keys its by_* blocks
      (a missing horizon bins as "session", as the meta does); and the
      source types a record's `source_validation.sources[]` cite (a record
      counts once in each type it cites). Each bucket is
      confirmed/total/pct over CONFIRMED and CORRECTED only; each axis says
      how many records carry the field (`present`). It also reports:
        - outcomes: every record by outcome, EXPIRED and UNRESOLVABLE
          included, for non-rate mining;
        - twins: ids in both stages, and those whose outcome differs (the
          live copy is fresher on those; the meta scores the archive copy);
        - candidates: buckets with at least --min-n (default 3) scoreable
          records whose rate is 10 points or more from overall accuracy,
          largest first, each with frequency and synthesized_from (the
          newest --max-ids ids, default 25; 0 lists all).
      Cross-checks overall accuracy as calibration does, and the horizon,
      depth, type and confidence-band buckets against the meta's by_*
      blocks; any disagreement exits 1. Whether a candidate is a pattern,
      and naming it, stays with the model.

  heuristic-usage [--today YYYY-MM-DD]
      Step 5.3. Reads selection and generation heuristics through
      `meta-read.sh` and reports:
        - applied: times_applied > 0
        - top three by times_applied
        - retirement candidates: never applied and added more than 30 days
          ago
        - mature: applied 5 or more times
      Whether a mature heuristic correlates with good outcomes stays with
      the model.

Exit: 0 ok; 1 a read failed, or a calibration or patterns cross-check
disagreed (the JSON says which); 2 usage.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPTS_DIR.parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
from _runtime_bash import BASH  # noqa: E402  guard-580

SCOREABLE = ("CONFIRMED", "CORRECTED")
# (label, low inclusive, high exclusive, midpoint or None for the open band)
BINS = (("<50%", 0.0, 0.50, None), ("50-59%", 0.50, 0.60, 0.55), ("60-69%", 0.60, 0.70, 0.65),
        ("70-79%", 0.70, 0.80, 0.75), ("80-89%", 0.80, 0.90, 0.85), ("90-100%", 0.90, 1.0001, 0.95))
SLICE = ("40-49%", 0.40, 0.50)
RECONCILE_TOLERANCE_PP = 0.1
HEURISTIC_FILES = (("goal-selection-strategy.yaml", "selection_heuristics"),
                   ("aspiration-generation-strategy.yaml", "generation_heuristics"))
STALE_DAYS = 30
MATURE_APPLIED = 5


def _run(name, *argv, stdin=None):
    """Run core/scripts/<name>; returns (rc, stdout, stderr)."""
    p = subprocess.run(
        [BASH, (SCRIPTS_DIR / name).as_posix(), *argv],
        input=stdin, capture_output=True, text=True, timeout=300,
        cwd=str(PROJECT_ROOT),
    )
    return p.returncode, p.stdout, p.stderr


def _json(rc, out):
    if rc != 0:
        return None
    try:
        return json.loads(out)
    except ValueError:
        return None


def _rows(got):
    if isinstance(got, list):
        return [r for r in got if isinstance(r, dict)]
    if isinstance(got, dict):
        for key in ("records", "items", "results"):
            if isinstance(got.get(key), list):
                return [r for r in got[key] if isinstance(r, dict)]
    return None


def _conf(rec):
    c = rec.get("confidence")
    if isinstance(c, bool) or not isinstance(c, (int, float)):
        return None
    return float(c)


def _pct(n, d):
    return round(n / d * 100, 1) if d else None


# ---------------------------------------------------------------------------
# calibration
# ---------------------------------------------------------------------------

def union(resolved, archived):
    by_id, no_id = {}, []
    for rec in list(resolved) + list(archived):   # archive second: its copy wins
        rid = rec.get("id")
        if rid is None:
            no_id.append(rec)
        else:
            by_id[rid] = rec
    return list(by_id.values()) + no_id


def population(resolved, archived):
    return [r for r in union(resolved, archived) if r.get("outcome") in SCOREABLE]


def _bin_stats(label, recs, midpoint):
    n = len(recs)
    confirmed = sum(1 for r in recs if r["outcome"] == "CONFIRMED")
    stated = [_conf(r) for r in recs]
    mean_stated = sum(stated) / n if n else None
    expected = midpoint if midpoint is not None else mean_stated
    actual = confirmed / n if n else None
    types = {}
    for r in recs:
        t = r.get("type") or "untyped"
        d = types.setdefault(t, {"confirmed": 0, "total": 0})
        d["total"] += 1
        d["confirmed"] += r["outcome"] == "CONFIRMED"
    for d in types.values():
        d["pct"] = _pct(d["confirmed"], d["total"])
    return {"bin": label, "total": n, "confirmed": confirmed,
            "expected_pct": None if expected is None else round(expected * 100, 1),
            "actual_pct": None if actual is None else round(actual * 100, 1),
            "calibration_error_pp": None if n == 0 else round(abs(expected - actual) * 100, 1),
            "mean_stated_pct": None if mean_stated is None else round(mean_stated * 100, 1),
            "by_type": types}


def calibrate(scoreable):
    with_conf = [r for r in scoreable if _conf(r) is not None]
    bins = []
    for label, lo, hi, mid in BINS:
        bins.append(_bin_stats(label, [r for r in with_conf if lo <= _conf(r) < hi], mid))
    slice_recs = [r for r in with_conf if SLICE[1] <= _conf(r) < SLICE[2]]
    by_cat = {}
    for r in scoreable:
        d = by_cat.setdefault(r.get("category") or "uncategorized", {"confirmed": 0, "total": 0})
        d["total"] += 1
        d["confirmed"] += r["outcome"] == "CONFIRMED"
    for d in by_cat.values():
        d["pct"] = _pct(d["confirmed"], d["total"])
    n_all = len(scoreable)
    conf_all = sum(1 for r in scoreable if r["outcome"] == "CONFIRMED")
    n_c = len(with_conf)
    hits = [1.0 if r["outcome"] == "CONFIRMED" else 0.0 for r in with_conf]
    acc_c = sum(hits) / n_c if n_c else None
    mean_c = sum(_conf(r) for r in with_conf) / n_c if n_c else None
    bias = None if n_c == 0 else round(mean_c - acc_c, 3)
    brier = None
    if n_c:
        bs = sum((_conf(r) - h) ** 2 for r, h in zip(with_conf, hits)) / n_c
        unc = acc_c * (1 - acc_c)
        rel = res_ = 0.0
        for label, lo, hi, _mid in BINS:
            grp = [(_conf(r), h) for r, h in zip(with_conf, hits) if lo <= _conf(r) < hi]
            if grp:
                fk = sum(c for c, _ in grp) / len(grp)
                ok = sum(h for _, h in grp) / len(grp)
                rel += len(grp) * (fk - ok) ** 2
                res_ += len(grp) * (ok - acc_c) ** 2
        brier = {"brier": round(bs, 4), "uncertainty": round(unc, 4),
                 "reliability": round(rel / n_c, 4), "resolution": round(res_ / n_c, 4),
                 "skill_score": None if unc == 0 else round(1 - bs / unc, 3)}
    return {"scoreable": n_all, "with_confidence": n_c, "without_confidence": n_all - n_c,
            "overall_accuracy_pct": _pct(conf_all, n_all),
            "accuracy_with_confidence_pct": None if acc_c is None else round(acc_c * 100, 1),
            "mean_stated_pct": None if mean_c is None else round(mean_c * 100, 1),
            "bias": bias,
            "bias_direction": None if bias is None else ("overconfident" if bias > 0 else
                                                         "underconfident" if bias < 0 else "calibrated"),
            "brier": brier,
            "bins": bins, "slice_40_49": _bin_stats(SLICE[0], slice_recs, None),
            "by_category": by_cat}


def _load_stages():
    """Both stages, or the failures that stopped the read."""
    failures, stages = [], {}
    for stage in ("resolved", "archived"):
        rc, out, err = _run("pipeline-read.sh", "--stage", stage)
        rows = _rows(_json(rc, out))
        if rows is None:
            failures.append(f"pipeline-read.sh --stage {stage}: rc={rc} {err.strip()[:200]}")
        stages[stage] = rows or []
    return stages, failures


def _reconcile_meta(res, failures):
    """Compare res's overall accuracy with the meta's; returns the meta's accuracy block."""
    rc, out, err = _run("pipeline-read.sh", "--meta")
    meta = _json(rc, out)
    acc = (meta or {}).get("accuracy") or {}
    meta_pct = acc.get("accuracy_pct")
    if isinstance(meta_pct, bool) or not isinstance(meta_pct, (int, float)):
        failures.append(f"pipeline-read.sh --meta: no accuracy.accuracy_pct (rc={rc} {err.strip()[:120]})")
        res.update(reconciled=False, meta_accuracy_pct=None)
        return None
    ours = res["overall_accuracy_pct"] or 0.0
    res["meta_accuracy_pct"] = meta_pct
    res["meta_total_resolved"] = acc.get("total_resolved")
    res["reconciled"] = abs(ours - meta_pct) <= RECONCILE_TOLERANCE_PP
    if not res["reconciled"]:
        failures.append(f"population disagrees with pipeline meta: {ours}% of {res['scoreable']} "
                        f"vs {meta_pct}% of {res['meta_total_resolved']}")
    return acc


def calibration():
    stages, failures = _load_stages()
    if failures:
        return {"failures": failures}
    res = calibrate(population(stages["resolved"], stages["archived"]))
    res["fetched"] = {k: len(v) for k, v in stages.items()}
    _reconcile_meta(res, failures)
    res["failures"] = failures
    return res


# ---------------------------------------------------------------------------
# patterns
# ---------------------------------------------------------------------------

MIN_N = 3
MIN_DELTA_PP = 10.0
MAX_IDS = 25


def _band(rec):
    c = _conf(rec)
    if c is None:
        return None
    return "high" if c >= 0.80 else "medium" if c >= 0.65 else "low"


def _truthy(field):
    return lambda rec: rec.get(field) or None


def _source_types(rec):
    sv = rec.get("source_validation")
    srcs = sv.get("sources") if isinstance(sv, dict) else None
    if not isinstance(srcs, list) or not srcs:
        return None
    types = set()
    for s in srcs:
        t = s.get("source_type") if isinstance(s, dict) else None
        types.add(t if isinstance(t, str) and t else "untyped")
    return sorted(types)


# (axis, bucket keys of a record (None = field absent), meta block it must match, field present?)
# The four meta axes key exactly as pipeline.compute_meta does.
AXES = (
    ("category", lambda r: r.get("category") or "uncategorized", None, _truthy("category")),
    ("confidence_band", _band, "by_confidence_band", _band),
    ("depth", _truthy("depth"), "by_depth", _truthy("depth")),
    ("horizon", lambda r: r.get("horizon", "session"), "by_time_horizon", _truthy("horizon")),
    ("type", _truthy("type"), "by_type", _truthy("type")),
    ("source_type", _source_types, None, _source_types),
)


def _newest(ids, limit):
    ids = sorted((i for i in ids if i is not None), key=str, reverse=True)
    return ids if limit == 0 else ids[:limit]


def mine(records, min_n=MIN_N, max_ids=MAX_IDS):
    """Group the union on the six axes; rates over CONFIRMED and CORRECTED only."""
    scoreable = [r for r in records if r.get("outcome") in SCOREABLE]
    n_all = len(scoreable)
    overall = _pct(sum(r["outcome"] == "CONFIRMED" for r in scoreable), n_all)
    outcomes = {}
    for r in records:
        k = r.get("outcome") or "(none)"
        outcomes[k] = outcomes.get(k, 0) + 1
    axes, candidates = {}, []
    for axis, keys, _meta_key, present in AXES:
        buckets = {}
        for r in scoreable:
            ks = keys(r)
            for k in (ks if isinstance(ks, list) else [] if ks is None else [ks]):
                b = buckets.setdefault(k, {"confirmed": 0, "total": 0, "ids": []})
                b["total"] += 1
                b["confirmed"] += r["outcome"] == "CONFIRMED"
                b["ids"].append(r.get("id"))
        out = {}
        for k, b in sorted(buckets.items(), key=lambda kv: (-kv[1]["total"], str(kv[0]))):
            pct = _pct(b["confirmed"], b["total"])
            out[k] = {"confirmed": b["confirmed"], "total": b["total"], "pct": pct}
            delta = None if overall is None else round(pct - overall, 1)
            if delta is not None and b["total"] >= min_n and abs(delta) >= MIN_DELTA_PP:
                shown = _newest(b["ids"], max_ids)
                candidates.append({"axis": axis, "bucket": k, "frequency": b["total"],
                                   "confirmed": b["confirmed"], "pct": pct, "delta_pp": delta,
                                   "synthesized_from": shown,
                                   "ids_shown": f"{len(shown)}/{b['total']}"})
        n_present = sum(1 for r in scoreable if present(r) is not None)
        axes[axis] = {"present": f"{n_present}/{n_all}", "buckets": out}
    candidates.sort(key=lambda c: (-c["frequency"], -abs(c["delta_pp"]), c["axis"], str(c["bucket"])))
    return {"scoreable": n_all, "overall_accuracy_pct": overall, "min_n": min_n,
            "min_delta_pp": MIN_DELTA_PP, "candidates": candidates, "outcomes": outcomes, "axes": axes}


def twins(resolved, archived):
    live = {r.get("id"): r for r in resolved if r.get("id") is not None}
    both = [r for r in archived if r.get("id") in live]
    differ = sorted(r["id"] for r in both if r.get("outcome") != live[r["id"]].get("outcome"))
    return {"count": len({r["id"] for r in both}), "outcome_differs": differ}


def _axis_check(res, acc, failures):
    """Each meta axis must hold the same buckets, totals and confirmed counts as ours."""
    check = {}
    for axis, _keys, meta_key, _present in AXES:
        if meta_key is None:
            continue
        ours = json.loads(json.dumps({k: [b["total"], b["confirmed"]]
                                      for k, b in res["axes"][axis]["buckets"].items()}))
        block = acc.get(meta_key)
        if block is None and not ours and not acc.get("total_resolved"):
            block = {}  # a world's first meta file has no by_* block, and with nothing resolved none is missing
        if not isinstance(block, dict):
            check[axis] = f"meta has no accuracy.{meta_key}"
        else:
            theirs = {k: [v.get("total"), v.get("confirmed")] for k, v in block.items() if isinstance(v, dict)}
            diff = sorted(k for k in set(ours) | set(theirs) if ours.get(k) != theirs.get(k))
            check[axis] = "match" if not diff else f"differs on {', '.join(diff)}"
        if check[axis] != "match":
            failures.append(f"{axis} buckets disagree with pipeline meta {meta_key}: {check[axis]}")
    res["meta_axis_check"] = check


def patterns(min_n=MIN_N, max_ids=MAX_IDS):
    stages, failures = _load_stages()
    if failures:
        return {"failures": failures}
    res = mine(union(stages["resolved"], stages["archived"]), min_n, max_ids)
    res["fetched"] = {k: len(v) for k, v in stages.items()}
    res["twins"] = twins(stages["resolved"], stages["archived"])
    acc = _reconcile_meta(res, failures)
    if acc is not None:
        _axis_check(res, acc, failures)
    res["failures"] = failures
    return res


# ---------------------------------------------------------------------------
# heuristic-usage
# ---------------------------------------------------------------------------

def _parse_date(s):
    if isinstance(s, _dt.date):
        return s if not isinstance(s, _dt.datetime) else s.date()
    try:
        return _dt.date.fromisoformat(str(s)[:10])
    except (TypeError, ValueError):
        return None


def usage(heuristics, today):
    def applied(h):
        try:
            return int(h.get("times_applied") or 0)
        except (TypeError, ValueError):
            return 0
    used = [h for h in heuristics if applied(h) > 0]
    stale = []
    for h in heuristics:
        added = _parse_date(h.get("added"))
        if applied(h) == 0 and added is not None and (today - added).days > STALE_DAYS:
            stale.append({"id": h.get("id"), "file": h.get("_file"), "added": str(added)})
    top = sorted(used, key=applied, reverse=True)[:3]
    return {"total": len(heuristics), "applied": len(used),
            "top": [{"id": h.get("id"), "times_applied": applied(h)} for h in top],
            "retirement_candidates": stale,
            "undated_unused": [h.get("id") for h in heuristics if applied(h) == 0 and _parse_date(h.get("added")) is None],
            "mature": [{"id": h.get("id"), "file": h.get("_file"), "times_applied": applied(h)}
                       for h in used if applied(h) >= MATURE_APPLIED]}


def heuristic_usage(today=None):
    today = today or _dt.date.today()
    failures, all_h = [], []
    for fname, field in HEURISTIC_FILES:
        rc, out, err = _run("meta-read.sh", fname, "--field", field, "--json")
        got = _json(rc, out)
        if rc != 0:
            failures.append(f"meta-read.sh {fname}: rc={rc} {err.strip()[:200]}")
            continue
        for h in got if isinstance(got, list) else []:
            if isinstance(h, dict):
                all_h.append(dict(h, _file=fname))
    res = usage(all_h, today)
    lines = [f"▸ Meta-heuristic usage: {res['applied']}/{res['total']} applied at least once",
             "  Top-used: " + (", ".join(f"{t['id']} ({t['times_applied']})" for t in res["top"]) or "none")]
    if res["retirement_candidates"]:
        lines.append(f"  Retirement candidates ({len(res['retirement_candidates'])}): "
                     + ", ".join(str(c["id"]) for c in res["retirement_candidates"])
                     + f" (zero applications, >{STALE_DAYS} days old)")
    res["lines"] = lines
    res["failures"] = failures
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("calibration")
    pt = sub.add_parser("patterns")
    pt.add_argument("--min-n", type=int, default=MIN_N)
    pt.add_argument("--max-ids", type=int, default=MAX_IDS)
    h = sub.add_parser("heuristic-usage")
    h.add_argument("--today")
    a = ap.parse_args(argv)
    if a.cmd == "calibration":
        res = calibration()
    elif a.cmd == "patterns":
        if a.min_n < 1 or a.max_ids < 0:
            ap.error("--min-n must be 1 or more and --max-ids 0 or more")
        res = patterns(a.min_n, a.max_ids)
    else:
        today = _parse_date(a.today) if a.today else None
        if a.today and today is None:
            ap.error("--today must be YYYY-MM-DD")
        res = heuristic_usage(today)
    print(json.dumps(res, indent=2, default=str))
    return 1 if res.get("failures") else 0


if __name__ == "__main__":
    sys.exit(main())
